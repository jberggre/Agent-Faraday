"""Read-only payloads that are not part of the composite snapshot."""
from __future__ import annotations

import base64
import contextlib
import io
import os
import sqlite3
from datetime import UTC, datetime
import time
from pathlib import Path
from typing import Any

from .. import agents as agents_mod
from .. import budget as budget_mod
from .. import config as config_mod
from .. import knowledge as knowledge_mod
from .. import paths
from .. import session as session_mod
from ..dashboard import control as dashboard_control
from ..outbox import DigestMismatch
from .. import plugin_api


def _now() -> str:
    return datetime.now(UTC).isoformat()


def config_summary(cfg: dict[str, Any]) -> dict[str, Any]:
    """The safe parts of config. Values that can hold a credential are omitted."""
    site_extensions = plugin_api.active().site_extensions
    site = config_mod.get(cfg, "operator", "site", default={}) or {}
    tunnel = config_mod.get(cfg, "operator", "tunnel", default={}) or {}
    if not isinstance(site, dict):
        site = {}
    if not isinstance(tunnel, dict):
        tunnel = {}
    control_cfg = config_mod.get(cfg, "control", default={}) or {}
    if not isinstance(control_cfg, dict):
        control_cfg = {}
    roster = config_mod.get(cfg, "models", "roster", default={}) or {}
    model_rows: list[dict[str, Any]] = []
    if isinstance(roster, dict):
        for name, spec in roster.items():
            if not isinstance(spec, dict):
                continue
            model_rows.append(
                {
                    "name": name,
                    "model": spec.get("model"),
                    "keep_alive": spec.get("keep_alive"),
                    "context_tokens": spec.get("context_tokens"),
                }
            )
    personas = config_mod.get(cfg, "personas", default={}) or {}
    persona_names = sorted(personas) if isinstance(personas, dict) else []
    safe_control = {
        key: control_cfg[key]
        for key in (
            "snapshot_interval_s",
            "max_chat_sessions",
            "chat_approval_timeout_s",
            "rate_limit_per_min",
            "max_body_bytes",
        )
        if key in control_cfg
    }
    return {
        "at": _now(),
        "redacted": True,
        "system": {
            "project_name": config_mod.get(cfg, "system", "project_name"),
            "organization": config_mod.get(cfg, "system", "organization"),
            "primary_hub": config_mod.get(cfg, "system", "primary_hub"),
        },
        "operator": {
            "site": {
                "command": site.get("command"),
                "cwd": site.get("cwd"),
                "url": site.get("url"),
                "unit": site.get("unit"),
                "startup_timeout_s": site.get("startup_timeout_s"),
            },
            "tunnel": {
                "provider": tunnel.get("provider"),
                "unit": tunnel.get("unit"),
            },
        },
        **{k: v for ext in site_extensions.values() if ext.config_echo is not None and callable(ext.config_echo) for k, v in (ext.config_echo(cfg) or {}).items()},
        "payments": {
            "provider": config_mod.get(cfg, "payments", "provider"),
            "mode": config_mod.get(cfg, "payments", "mode"),
        },
        "thermal": config_mod.get(cfg, "thermal", default={}) or {},
        "gpu": {
            "guard_mb": config_mod.get(cfg, "gpu", "guard_mb"),
        },
        "daemon": {
            "sprints_enabled": config_mod.get(cfg, "daemon", "sprints_enabled"),
            "gpu_minutes_per_day": config_mod.get(cfg, "daemon", "gpu_minutes_per_day"),
            "interval_s": config_mod.get(cfg, "daemon", "interval_s"),
        },
        "offload": {
            "enabled": config_mod.get(cfg, "offload", "enabled"),
            "chain": config_mod.get(cfg, "offload", "chain", default=[]),
            "max_runs_per_day": config_mod.get(cfg, "offload", "max_runs_per_day"),
        },
        "models": {
            "local_ollama_host": config_mod.get(cfg, "models", "local_ollama_host"),
            "local_llama_host": config_mod.get(cfg, "models", "local_llama_host"),
            "roster": model_rows,
        },
        "personas": persona_names,
        "control": safe_control,
        "paths": {
            "data_dir": str(config_mod.data_dir(cfg)),
            "state_dir": str(paths.subdir("state")),
            "config": str(cfg.get("_source_path") or config_mod.DEFAULT_CONFIG),
        },
    }


def connectors() -> dict[str, Any]:
    from .. import connectors as connectors_mod

    return {
        "at": _now(),
        "rows": connectors_mod.rows(),
        "owner_file_error": connectors_mod.owner_file_error(),
    }


def connector_install(body: dict[str, Any]) -> dict[str, Any]:
    from .. import connectors as connectors_mod

    connector_id = str((body or {}).get("id") or "").strip().lower()
    return connectors_mod.install(connector_id)


def connector_add(body: dict[str, Any]) -> dict[str, Any]:
    from .. import connectors as connectors_mod

    if not isinstance(body, dict):
        raise ValueError("send a JSON object")
    return connectors_mod.add(
        body.get("name"),
        command=body.get("command"),
        args=body.get("args"),
        needs=body.get("needs"),
        summary=body.get("summary", ""),
        url=body.get("url"),
    )


def connector_switch(body: dict[str, Any], on: bool, manager: Any) -> dict[str, Any]:
    from .. import connectors as connectors_mod

    wanted = body.get("id")
    return connectors_mod.enable(wanted, manager) if on else connectors_mod.disable(wanted)


def connector_remove(body: dict[str, Any]) -> dict[str, Any]:
    from .. import connectors as connectors_mod

    if not isinstance(body, dict):
        raise ValueError("send a JSON object")
    return connectors_mod.remove(body.get("id"))


def market_payload() -> dict[str, Any]:
    from .. import market as market_mod

    found = market_mod.discover(Path.home())
    discovered = {
        row["name"]: row for row in found if row.get("source") == "faraday"
    }
    enabled = [
        {
            **discovered.get(row["name"], {}),
            **row,
            "origin": row["source"],
            "source": "faraday",
        }
        for row in market_mod.installed()
    ]
    problems = [
        {
            "name": row.get("name", ""),
            "source": row.get("source", ""),
            "reason": row.get("reason", ""),
            "warnings": row.get("warnings", []),
        }
        for row in found
        if not row.get("ok")
    ]
    problems.extend(
        {
            "name": row["name"],
            "source": "faraday",
            "reason": "files changed since approval" if row["changed"] else "",
            "warnings": [],
        }
        for row in enabled
        if row["changed"]
    )
    return {
        "found": found,
        "enabled": enabled,
        "shared": market_mod.status(),
        "problems": problems,
        "catalog": market_mod.catalog(),
    }


_FOUND_SKILLS: tuple[float, int] = (float("-inf"), 0)
FOUND_SKILLS_S = 300.0


def found_skills() -> int:
    """How many skills other tools keep on this computer. Walking those folders is slow, so not every time."""
    global _FOUND_SKILLS
    from .. import market as market_mod

    read_at, count = _FOUND_SKILLS
    if time.monotonic() - read_at > FOUND_SKILLS_S:
        found = market_mod.discover(Path.home())
        count = sum(1 for row in found if row.get("ok") and row.get("source") != "faraday")
        _FOUND_SKILLS = (time.monotonic(), count)
    return count


def _tool_display_names(tool_ids: list[str], tools_map: dict[str, Any]) -> list[str]:
    return [tools_map[tid].name if tid in tools_map else str(tid) for tid in tool_ids]


def _check_addon_tools(tools: Any) -> list[str]:
    from .. import everywhere as everywhere_mod

    if not isinstance(tools, list) or not tools:
        raise ValueError("tools must be a non-empty list of known tool ids")
    out: list[str] = []
    for item in tools:
        if not isinstance(item, str) or item not in everywhere_mod.TOOLS:
            raise ValueError(f"unknown tool {item!r}")
        out.append(item)
    return out


def addons_support(item_id: str) -> dict[str, Any]:
    from .. import everywhere as everywhere_mod

    return {"ok": True, "id": item_id, "tools": everywhere_mod.support(item_id)}


def addons_share(body: dict[str, Any]) -> dict[str, Any]:
    from .. import everywhere as everywhere_mod

    if not isinstance(body, dict):
        raise ValueError("send a JSON object")
    tools = _check_addon_tools(body.get("tools"))
    return everywhere_mod.share(body.get("id"), tools)


def addons_unshare(body: dict[str, Any]) -> dict[str, Any]:
    from .. import everywhere as everywhere_mod

    if not isinstance(body, dict):
        raise ValueError("send a JSON object")
    raw_tools = body.get("tools")
    tools = _check_addon_tools(raw_tools) if raw_tools is not None else None
    return everywhere_mod.unshare(body.get("id"), tools)


def _connector_id(raw_id: Any) -> str:
    if not isinstance(raw_id, str):
        return ""
    text = raw_id.strip()
    if not text:
        return ""
    if ":" in text:
        kind, ident = text.split(":", 1)
        if kind != "connector":
            return ""
        text = ident.strip()
    if not text or "/" in text or "\\" in text or any(ch.isspace() for ch in text):
        return ""
    return text.lower()


def addons_folders(path: str = "") -> dict[str, Any]:
    from .. import folders as folders_mod

    return {"ok": True, **folders_mod.listing(path)}


def addons_setup(item_id: str) -> dict[str, Any] | None:
    from .. import connectors as connectors_mod
    from .. import setup_steps

    if not isinstance(item_id, str) or not item_id.startswith("connector:"):
        return None
    cid = _connector_id(item_id)
    connector = connectors_mod.get(cid) if cid else None
    if connector is None or connector.kind != "mcp":
        return None
    return {
        "ok": True,
        "id": f"connector:{connector.id}",
        "name": connector.name,
        "steps": setup_steps.steps(connector),
    }


def addons_setup_folder(body: dict[str, Any], workbench: Any) -> dict[str, Any]:
    from .. import connectors as connectors_mod
    from .. import folders as folders_mod
    from .. import setup_steps

    if not isinstance(body, dict):
        raise ValueError("send a JSON object")
    raw_id = body.get("id")
    cid = _connector_id(raw_id)
    connector = connectors_mod.get(cid) if cid else None
    if connector is None or connector.kind != "mcp":
        raise ValueError(f"unknown add-on {raw_id!r}")
    raw_env = body.get("env")
    if not isinstance(raw_env, str) or not raw_env.strip():
        raise ValueError("env is required")
    env = raw_env.strip()
    if env not in connector.needs:
        raise ValueError(f"{env} is not needed by {connector.name}")
    step = next((row for row in setup_steps.steps(connector) if row["env"] == env), None)
    if step is None or step["kind"] != "folder":
        raise ValueError(f"{env} is not a folder setting")
    raw_path = body.get("path")
    if not isinstance(raw_path, str):
        raise folders_mod.FolderError("Folder path must be text.")
    chosen = folders_mod.choose(raw_path)
    workbench.save_connector_secret(env, chosen)
    return {"ok": True, "path": chosen}


def addons_setup_test(body: dict[str, Any], manager: Any) -> dict[str, Any]:
    from .. import connectors as connectors_mod
    from .. import setup_steps

    if not isinstance(body, dict):
        raise ValueError("send a JSON object")
    raw_id = body.get("id")
    cid = _connector_id(raw_id)
    try:
        if not cid:
            raise connectors_mod.ConnectorError(f"unknown connector {raw_id!r}")
        connector = connectors_mod.get(cid)
        if connector is not None and connector.kind != "mcp":
            raise connectors_mod.ConnectorError(f"unknown connector {raw_id!r}")
        for row in setup_steps.steps(connector) if connector is not None else []:
            held = os.environ.get(row["env"], "").strip() if row["kind"] == "folder" else ""
            if held and not Path(held).is_dir():
                raise connectors_mod.ConnectorError(f"the folder for {row['env']} does not exist any more")
        if not connectors_mod.is_installed(cid):
            installed = connectors_mod.install(cid)
            if not installed.get("ok"):
                raise connectors_mod.ConnectorError(
                    str(installed.get("reason") or "could not install add-on")
                )
        result = connectors_mod.enable(cid, manager)
        return {"ok": True, "tools": list(result.get("tools") or [])}
    except (connectors_mod.ConnectorError, ValueError) as exc:
        if cid:
            with contextlib.suppress(Exception):
                connectors_mod.disable(cid)
        reason = str(exc)
        asked = connectors_mod.get(cid) if cid else None
        kinds = {row["kind"] for row in setup_steps.steps(asked)} if asked is not None else {"key", "folder"}
        return {
            "ok": False,
            "words": setup_steps.words(reason, key=bool(kinds & {"key", "value"}), folder="folder" in kinds),
            "detail": reason[:500],
        }


def directories_search(words: str = "", *, browse: bool = False, source: str = "", limit: int = 60) -> dict[str, Any]:
    from .. import directories as directories_mod

    return {
        "ok": True,
        **directories_mod.status(),
        "results": directories_mod.search(words, limit=limit, browse=browse, source=source),
    }


def directories_refresh() -> dict[str, Any]:
    from .. import directories as directories_mod

    return {"ok": True, **directories_mod.refresh()}


def tool_addons_payload() -> dict[str, Any]:
    from .. import tool_addons as tool_addons_mod

    return {"ok": True, "tools": tool_addons_mod.installed()}


def _directory_entry(body: Any) -> dict[str, Any]:
    """The add-on a request names: where it comes from is read here, never taken from the request."""
    from .. import directories as directories_mod
    from .. import parts as parts_mod

    key = body.get("key") if isinstance(body, dict) else None
    entry = directories_mod.read().get(key) if isinstance(key, str) else None
    if entry is None:
        raise parts_mod.PartsError("that add-on is not in the directories Faraday has read")
    return entry


def directory_fetch(body: Any) -> dict[str, Any]:
    from .. import parts as parts_mod

    entry = _directory_entry(body)
    if body.get("commit") != entry["commit"]:
        raise parts_mod.PartsError("the directories were read again since it was shown; look at it again")
    return {"ok": True, "entry": entry, **parts_mod.parts(parts_mod.fetch(entry))}


def directory_install(body: Any) -> dict[str, Any]:
    from .. import parts as parts_mod

    entry = _directory_entry(body)
    if body.get("commit") != entry["commit"]:
        raise parts_mod.PartsError("the directories were read again since it was shown; look at it again")
    return parts_mod.install(entry, {"connections": body.get("connections"), "skills": body.get("skills")})


def addons_payload(workbench: Any) -> dict[str, Any]:
    from .. import accounts as accounts_mod
    from .. import addons as addons_mod
    from .. import connectors as connectors_mod
    from .. import everywhere as everywhere_mod
    from .. import market as market_mod

    def connector_source() -> dict[str, Any]:
        rows = connectors_mod.rows()
        return {
            "rows": rows,
            "gone": connectors_mod.gone(),
            "changed": connectors_mod.changed(),
            "problem": connectors_mod.owner_file_error(),
        }

    def skill_source() -> list[dict[str, Any]]:
        return market_mod.installed()

    def plugin_source() -> list[dict[str, Any]]:
        service = getattr(workbench, "plugin_registry", None)
        return service.list().get("plugins", []) if service is not None else []

    def account_source() -> Any:
        return accounts_mod.store.scan()

    shared_raw: dict[str, list[str]] = {}

    def shared_source() -> dict[str, list[str]]:
        nonlocal shared_raw
        shared_raw = everywhere_mod.shared()
        return {
            item_id: _tool_display_names(tool_ids, everywhere_mod.TOOLS)
            for item_id, tool_ids in shared_raw.items()
        }

    payload = addons_mod.listing(
        connectors=connector_source,
        skills=skill_source,
        found_skills=found_skills,
        plugins=plugin_source,
        accounts=account_source,
        shared=shared_source,
    )
    present_ids = {item["id"] for item in payload["items"]}
    unread = {problem["source"] for problem in payload["problems"]}  # not read is not the same as gone
    if "your own connectors" in unread:
        unread.add("connectors")
    payload["left_behind"] = [
        {
            "id": item_id,
            "name": item_id.split(":", 1)[1] if ":" in item_id else item_id,
            "tools": _tool_display_names(tool_ids, everywhere_mod.TOOLS),
        }
        for item_id, tool_ids in shared_raw.items()
        if item_id not in present_ids and f"{item_id.split(':', 1)[0]}s" not in unread
    ]
    return payload


def _market_candidate(body: dict[str, Any]) -> dict[str, Any]:
    from .. import market as market_mod

    name = str(body.get("name") or "").strip()
    source = str(body.get("source") or "").strip().lower()
    path = str(body.get("path") or "").strip()
    if not name:
        raise ValueError("skill name is required")
    for row in market_mod.discover(Path.home()):
        if row["name"] != name or (source and row["source"] != source):
            continue
        if path and row["path"] != path:
            continue
        if row.get("ok"):
            return row
        raise ValueError(str(row.get("reason") or "skill cannot be read"))
    raise ValueError("skill is not in the current discovery list")


def _market_preview(path: Path, name: str, source: str) -> dict[str, Any]:
    from .. import market as market_mod

    before = market_mod._hash_tree(path)
    inspected = market_mod._inspect(path, source)
    if not inspected["ok"]:
        raise ValueError(str(inspected.get("reason") or "skill cannot be scanned"))
    try:
        text = (path / market_mod.SKILL_FILE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"skill text cannot be read: {exc}") from exc
    _metadata, body = market_mod._split_frontmatter(text)
    warnings = market_mod.scan(path)
    digest = market_mod._hash_tree(path)
    if digest != before:
        raise DigestMismatch("skill files changed while they were being scanned")
    return {
        "name": name,
        "source": source,
        "path": str(path),
        "body": (body or "").strip(),
        "digest": digest,
        "warnings": warnings,
        "note": market_mod.SCAN_NOTE,
    }


def market_action(action: str, body: dict[str, Any]) -> dict[str, Any]:
    from .. import market as market_mod

    if not isinstance(body, dict):
        raise ValueError("send a JSON object")
    name = str(body.get("name") or "").strip()
    if not name:
        raise ValueError("skill name is required")

    if action == "scan":
        candidate = _market_candidate(body)
        return {"ok": True, **_market_preview(Path(candidate["path"]), name, candidate["source"])}

    if action == "enable":
        installed = next((row for row in market_mod.installed() if row["name"] == name), None)
        expected = str(body.get("digest") or "")
        if installed is None:
            candidate = _market_candidate(body)
            preview = _market_preview(Path(candidate["path"]), name, candidate["source"])
            if not expected or expected != preview["digest"]:
                raise DigestMismatch("skill files changed since they were scanned")
            result = market_mod.install(candidate["path"])
            if not result.get("ok"):
                return result
            if expected != result.get("sha256"):
                raise DigestMismatch("skill files changed while they were being installed")
        elif expected:
            current = market_mod._hash_tree(Path(installed["path"]))
            if current != expected:
                raise DigestMismatch("skill files changed since they were scanned")
        if "send_along" in body:
            marked = market_mod.set_send_along(name, body["send_along"] is True)
            if not marked.get("ok"):
                return marked
        result = market_mod.enable(name)
    elif action == "approve":
        installed = next((row for row in market_mod.installed() if row["name"] == name), None)
        if installed is None:
            raise ValueError("skill is not installed")
        expected = str(body.get("digest") or "")
        if not expected:
            raise ValueError("scan the skill before approving it")
        current = market_mod._hash_tree(Path(installed["path"]))
        if current != expected:
            raise DigestMismatch("skill files changed since they were scanned")
        result = market_mod.approve(name, expected_sha256=expected)
        if result.get("status") == 409:
            raise DigestMismatch(str(result.get("reason") or "skill files changed since they were scanned"))
        if result.get("ok") and "send_along" in body:
            result = {**result, **market_mod.set_send_along(name, body["send_along"] is True)}
    elif action == "disable":
        result = market_mod.disable(name)
        if result.get("ok") and "send_along" in body:
            result = {**result, **market_mod.set_send_along(name, body["send_along"] is True)}
    elif action in {"share", "unshare"}:
        tool = str(body.get("tool") or "").strip().lower()
        if not tool:
            raise ValueError("tool is required")
        result = (
            market_mod.share(name, tool)
            if action == "share"
            else market_mod.unshare(name, tool)
        )
    else:
        raise ValueError(f"unknown market action: {action}")

    row = next((item for item in market_mod.installed() if item["name"] == name), None)
    return {**result, "skill": row} if row is not None else result


def autonomy_payload(cfg: dict[str, Any]) -> dict[str, Any]:
    from .. import autonomy as autonomy_mod
    from .. import daemon as daemon_mod
    from .. import goals as goals_mod

    payload = autonomy_mod.status(cfg)
    state = daemon_mod.load_state(cfg)
    payload["paused"] = bool(daemon_mod.is_paused(cfg, state))
    payload["focus"] = str(state.get("focus") or "")
    goals_file = goals_mod.load(cfg)
    payload["goals"] = [goal.as_dict() for goal in goals_file.goals]
    try:
        from .. import needs_owner as owner_mod

        payload["owner_open"] = len(owner_mod.open_items(cfg))
    except Exception:  # noqa: BLE001 - a missing queue is zero, not an error
        payload["owner_open"] = 0
    return payload


def autonomy_action(cfg: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from .. import autonomy as autonomy_mod
    from .. import daemon as daemon_mod
    from .. import sprint as sprint_mod

    autonomy_mod._ensure_shop()
    action = str((body or {}).get("action") or "").strip().lower()
    if action == "pause":
        result = daemon_mod.pause(cfg, str((body or {}).get("duration") or "2h"))
    elif action == "resume":
        result = daemon_mod.resume(cfg)
    elif action == "focus":
        facet = str((body or {}).get("facet") or "").strip().lower()
        if facet and facet not in autonomy_mod.FACETS:
            raise ValueError(f"unknown facet {facet!r}; choose one of {', '.join(autonomy_mod.FACETS)}")
        state = daemon_mod.load_state(cfg)
        state["focus"] = facet
        daemon_mod.save_state(cfg, state)
        result = {"ok": True, "focus": facet}
    elif action == "plan":
        result = sprint_mod.maybe_run(
            cfg, daemon_mod.load_state(cfg), blocking=False
        )
    else:
        raise ValueError("autonomy action must be pause, resume, focus or plan")
    return {**autonomy_payload(cfg), "result": result}


def _gpu_extend_step(cfg: dict[str, Any]) -> float:
    return budget_mod.extend_step(cfg)


def gpu_payload(cfg: dict[str, Any]) -> dict[str, Any]:
    day = budget_mod.local_day(cfg)
    state = budget_mod.load_state(cfg)
    spent = budget_mod.spent_minutes(state, day)
    cap = budget_mod.daily_cap(cfg)
    return {
        "day": day,
        "spent": spent,
        "cap": cap,
        "extra": budget_mod.extra_minutes(state, day),
        "remaining": round(max(0.0, cap - spent), 2),
        "extend_step_minutes": _gpu_extend_step(cfg),
    }


def gpu_extend(cfg: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    step = _gpu_extend_step(cfg)
    minutes = (body or {}).get("minutes", step)
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)):
        raise ValueError("minutes must be a number")
    summary = budget_mod.extend(cfg, minutes)
    return {**summary, "extend_step_minutes": step}


LIVE_MAX_WIDTH = 1920


def desktop_status(cfg: dict[str, Any]) -> dict[str, Any]:
    """Grant state and measured capabilities; never an image."""
    from .. import desktop as desktop_mod

    try:
        return {"at": _now(), **desktop_mod.status(cfg)}
    except Exception as exc:  # noqa: BLE001 - a broken X session is a report, not a 500
        return {
            "at": _now(),
            "ok": False,
            "enabled": False,
            "grant": None,
            "recent_grants": [],
            "detail": f"{type(exc).__name__}: {exc}",
        }


def desktop_capture(cfg: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """One grant-gated frame for the Screen panel.

    The capture goes through ``desktop.screenshot``, so the one gate that already
    exists decides: no live grant is a refusal, a revoked or expired grant is a
    refusal, the STOP file is a refusal. The frame is written under the data
    dir's capture folder on a single rolling name, so a panel left open cannot
    fill the disk and nothing lands in the repository. The bytes travel as
    base64 in the JSON reply for the owner's own loopback page; they are not
    logged anywhere.
    """
    from .. import desktop as desktop_mod

    folder = desktop_mod.capture_dir(cfg)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "live.png"
    result = desktop_mod.screenshot(cfg, path=target)
    if not result.get("ok"):
        return 403, {
            "ok": False,
            "at": _now(),
            "action": "screenshot",
            "error": {
                "code": "no_grant",
                "message": str(result.get("reason") or "capture refused"),
            },
        }
    try:
        payload = target.read_bytes()
    except OSError as exc:
        return 500, {
            "ok": False,
            "at": _now(),
            "action": "screenshot",
            "error": {"code": "capture_unreadable", "message": str(exc)},
        }
    media_type = "image/png"
    returned = payload
    captured = result.get("size")
    size = captured
    # A 6880-wide desktop encoded as base64 is ~7 MB per poll. The file on disk
    # keeps the full frame; the panel gets a readable one.
    try:
        from PIL import Image

        with Image.open(io.BytesIO(payload)) as image:
            if image.width > LIVE_MAX_WIDTH:
                height = max(1, round(image.height * LIVE_MAX_WIDTH / float(image.width)))
                resized = image.convert("RGB").resize((LIVE_MAX_WIDTH, height))
                buffer = io.BytesIO()
                resized.save(buffer, "PNG", optimize=True)
                returned = buffer.getvalue()
                size = [LIVE_MAX_WIDTH, height]
    except Exception:  # noqa: BLE001 - the full frame is better than no frame
        returned, size = payload, captured
    grant = desktop_mod.status(cfg).get("grant")
    return 200, {
        "ok": True,
        "at": _now(),
        "captured_at": result.get("at") or _now(),
        "grant": grant,
        "media_type": media_type,
        "image": base64.b64encode(returned).decode("ascii"),
        "bytes": len(returned),
        "sha256": result.get("sha256"),
        "size": size,
        "captured_size": captured,
        "path": str(target),
        "note": "the full frame stays on this disk; the panel gets a scaled copy in this reply",
    }


def skills() -> dict[str, Any]:
    roots = [config_mod.REPO_ROOT / "skills", paths.skills_dir()]
    rows: list[dict[str, Any]] = []
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.md")):
            title = ""
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    if line.startswith("#"):
                        title = line.lstrip("# ").strip()
                        break
            except OSError:
                pass
            rows.append(
                {
                    "name": path.relative_to(root).as_posix(),
                    "title": title or path.stem,
                    "source": "repo" if root == config_mod.REPO_ROOT / "skills" else "home",
                    "path": str(path),
                }
            )
    return {"at": _now(), "rows": rows}


def knowledge(cfg: dict[str, Any], *, query: str = "") -> dict[str, Any]:
    """Read-only counts; opening sqlite in mode=ro guarantees no schema writes."""
    raw = config_mod.get(cfg, "storage", "sqlite_path", default=None)
    db = Path(raw).expanduser() if raw else config_mod.data_dir(cfg) / "knowledge.db"
    if not db.is_file():
        return {
            "at": _now(),
            "available": False,
            "path": str(db),
            "detail": "knowledge database not found",
            "counts": {},
            "search": [],
        }
    counts: dict[str, int | None] = {}
    vector_enabled: bool | None = None
    error = ""
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        for table in (
            "system_rules",
            "memory_docs",
            "entities",
            "links",
            *knowledge_mod.EXTRA_COUNTS.values(),
            "verification_logs",
        ):
            try:
                counts[table] = int(
                    conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
                )
            except sqlite3.Error:
                counts[table] = None
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM sqlite_master WHERE name = 'memory_vec'"
            ).fetchone()
            vector_enabled = bool(row["n"]) if row is not None else None
        except sqlite3.Error:
            vector_enabled = None
        conn.close()
    except sqlite3.Error as exc:
        error = str(exc)
    return {
        "at": _now(),
        "available": not error,
        "path": str(db),
        "size_bytes": db.stat().st_size if db.exists() else 0,
        "vector_enabled": vector_enabled,
        "counts": counts,
        "query": query,
        "search": [],
        "detail": error or ("read-only counts; memory search arrives with Phase 4" if query else ""),
    }


def agents_payload() -> dict[str, Any]:
    try:
        return {"at": _now(), **agents_mod.load_roster().as_dict()}
    except Exception as exc:  # noqa: BLE001
        return {
            "at": _now(),
            "version": None,
            "agents": [],
            "owner_only_tools": [],
            "detail": f"{type(exc).__name__}: {exc}",
        }


def sessions_payload(limit: int = 10) -> dict[str, Any]:
    return {
        "at": _now(),
        "rows": session_mod.list_sessions(max(1, min(int(limit), 50))),
    }


def logs(unit: str, *, lines: int = 80) -> dict[str, Any]:
    try:
        result = dashboard_control.logs(unit, lines=max(1, min(int(lines), 300)))
        return {"at": _now(), **result}
    except Exception as exc:  # noqa: BLE001
        return {
            "at": _now(),
            "ok": False,
            "unit": unit,
            "text": "",
            "detail": f"{type(exc).__name__}: {exc}",
        }

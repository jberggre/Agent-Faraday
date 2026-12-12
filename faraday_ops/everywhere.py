"""Share add-ons with other tools, and take them back cleanly."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from . import config as config_mod
from . import connect_export as ce
from . import connectors
from . import market
from . import paths

ADDON_PREFIX = ce.ADDON_PREFIX
JOURNAL_NAME = "shared-add-ons.json"
COPIES_DIR = "shared-copies"
LOCK_FILE = "shared-add-ons.lock"
_PROCESS_LOCK = threading.Lock()


class EverywhereError(ValueError):
    """A share request that cannot be carried out as asked."""


@dataclass(frozen=True)
class Tool:
    id: str
    name: str
    binary: str
    connection: str | None
    skill: str | None


def _tool(tid: str, name: str, binary: str, connection: str | None) -> Tool:
    if tid == "claude":
        skill = "claude"
    elif tid in ("copilot", "opencode", "gemini"):
        skill = "agents"
    elif tid == "hermes":
        skill = "hermes"
    else:
        skill = None
    return Tool(tid, name, binary, connection, skill)


_TOOL_ROWS = (
    _tool("claude", "Claude", "claude", "claude"),
    _tool("copilot", "Copilot", "copilot", "copilot"),
    _tool("opencode", "OpenCode", "opencode", "opencode"),
    _tool("gemini", "Gemini", "gemini", "gemini"),
    _tool("qwen", "Qwen", "qwen", "qwen"),
    _tool("antigravity", "Antigravity", "agy", "antigravity"),
    _tool("hermes", "Hermes", "hermes", "hermes"),
)
TOOLS = {tool.id: tool for tool in _TOOL_ROWS}
TOOLS_BY_ID = TOOLS


def _journal_path() -> Path:
    return paths.home() / JOURNAL_NAME


def _copies_dir() -> Path:
    folder = paths.home() / COPIES_DIR
    folder.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(folder, 0o700)
    except OSError:
        pass
    return folder


def _lock_path() -> Path:
    folder = paths.home()
    folder.mkdir(parents=True, exist_ok=True)
    return folder / LOCK_FILE


def _atomic_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_journal() -> dict[str, dict[str, dict[str, Any]]]:
    path = _journal_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise EverywhereError(f"cannot read shared add-ons journal: {exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise EverywhereError(f"shared add-ons journal is damaged: {exc}") from exc
    if not isinstance(data, dict):
        raise EverywhereError("shared add-ons journal is damaged: not an object")
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for item_id, tools in data.items():
        if not isinstance(item_id, str) or not isinstance(tools, dict):
            raise EverywhereError("shared add-ons journal is damaged: bad mapping")
        clean_tools: dict[str, dict[str, Any]] = {}
        for tool, record in tools.items():
            if not isinstance(tool, str) or not isinstance(record, dict):
                raise EverywhereError("shared add-ons journal is damaged: bad mapping")
            path_text = record.get("path")
            key = record.get("key")
            entry = record.get("entry")
            if not isinstance(path_text, str) or not isinstance(key, str) or not isinstance(entry, dict):
                raise EverywhereError("shared add-ons journal is damaged: bad mapping")
            clean_tools[tool] = {"path": path_text, "key": key, "entry": entry}
        out[item_id] = clean_tools
    return out


def _write_journal(data: dict[str, dict[str, dict[str, Any]]]) -> None:
    _atomic_json(_journal_path(), data)


def _journal_lock():
    import fcntl
    path = _lock_path()
    handle = path.open("a+", encoding="utf-8")
    try:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except BaseException:
        handle.close()
        raise
    return handle


def _parse_item(item_id: str) -> tuple[str, str]:
    if not isinstance(item_id, str) or ":" not in item_id:
        raise EverywhereError(f"unknown add-on {item_id!r}")
    kind, ident = item_id.split(":", 1)
    if not ident or "/" in ident or "\\" in ident or any(char.isspace() for char in ident):
        raise EverywhereError(f"unknown add-on {item_id!r}")
    return kind, ident


def _skill_state(name: str) -> dict[str, Any] | None:
    for row in market.installed():
        if row.get("name") == name:
            return row
    return None


def installed(tool: Tool | str) -> bool:
    obj = TOOLS_BY_ID[tool] if isinstance(tool, str) else tool
    return shutil.which(obj.binary) is not None


_SECRET_QUERY_WORDS = frozenset({
    "key",
    "apikey",
    "token",
    "secret",
    "password",
    "passwd",
    "pass",
    "auth",
    "authorization",
    "credential",
    "credentials",
})
_SECRET_QUERY_SUBSTRINGS = (
    "apikey",
    "token",
    "secret",
    "password",
    "passwd",
    "credential",
    "authkey",
)


def _command_parts(mcp: dict[str, Any]) -> tuple[str, ...]:
    raw_command = mcp.get("command")
    if isinstance(raw_command, str):
        base: tuple[str, ...] = (raw_command,) if raw_command else ()
    elif isinstance(raw_command, (list, tuple)):
        base = tuple(str(part) for part in raw_command)
    else:
        base = ()
    args = tuple(str(part) for part in (mcp.get("args") or ()))
    return (*base, *args)


def _is_secret_query_key(key: str) -> bool:
    normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key).lower()
    words = [part for part in re.split(r"[^a-z0-9]+", normalized) if part]
    return any(word in _SECRET_QUERY_WORDS for word in words) or any(
        sub in normalized for sub in _SECRET_QUERY_SUBSTRINGS
    )


def support(item_id: str) -> list[dict[str, Any]]:
    """A row per tool saying what can be done and where it would go."""
    kind, ident = _parse_item(item_id)
    if kind == "connector":
        connector = connectors.get(ident)
        if connector is None:
            raise EverywhereError(f"unknown add-on {item_id!r}")
        if not any(row.id == connector.id for row in connectors.active()):
            return _rows(f"connector {ident!r} is not connected", None)
        if connector.kind != "mcp":
            return _rows(f"kind {connector.kind!r} cannot be shared", None)
        mcp = connector.mcp or {}
        arguments = list(_command_parts(mcp))
        url = mcp.get("url")
        url_text = str(url) if url is not None else ""
        texts = [*arguments, *([url_text] if url_text else [])]
        if any("${" in part for part in texts):
            return _rows("arguments or url hold ${NAME}; its value must not travel", None)
        if any(connectors.SECRET_ARG_RE.search(part) for part in texts):
            return _rows("arguments or url hold a literal key or secret", None)
        if url_text:
            try:
                parsed = urlsplit(url_text)
            except ValueError:
                return _rows("url is not valid", None)
            if parsed.username is not None or parsed.password is not None:
                return _rows("url holds credentials; they must not travel", None)
            for qkey, qval in parse_qsl(parsed.query, keep_blank_values=True):
                if qval and _is_secret_query_key(qkey):
                    return _rows("url query holds a key or token; it must not travel", None)
        needs = tuple(connector.needs)
        shared = _read_journal().get(item_id, {})
        return _rows("", None, needs=needs, shared=shared)
    if kind == "skill":
        skill = _skill_state(ident)
        if skill is None:
            raise EverywhereError(f"unknown add-on {item_id!r}")
        if not skill.get("enabled") or skill.get("changed"):
            return _rows(f"skill {ident!r} is not enabled and unchanged", None)
        return _rows("", ident, shared=_read_journal().get(item_id, {}))
    return _rows(f"kind {kind!r} cannot be shared", None)


def _rows(
    blocker: str,
    skill: str | None,
    *,
    needs: tuple[str, ...] = (),
    shared: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    shared = shared or {}
    home = Path.home()
    out: list[dict[str, Any]] = []
    for tool in TOOLS.values():
        present = installed(tool)
        where = ""
        if skill is not None:
            if tool.skill:
                where = str(home / market.TOOL_ROOTS[tool.skill] / f"faraday-{skill}")
            else:
                where = ""
        elif tool.connection:
            where = str(ce.TARGETS[tool.connection].path(home, config_mod.REPO_ROOT))
        elif tool.id in market.TOOL_ROOTS:
            where = str(home / market.TOOL_ROOTS[tool.id])
        level, why = "Works", ""
        if blocker:
            level, why = "Not possible", blocker
        elif not present:
            level, why = "Not possible", f"{tool.binary} is not installed"
        elif skill is not None and tool.skill is None:
            level, why = "Not possible", "skill folder for this tool is unverified"
        elif skill is None and tool.connection is None:
            level, why = "Not possible", "no place for a connection in this tool"
        elif needs:
            level, why = "Partly", "set " + ", ".join(needs) + " there"
        if skill is not None and level == "Works" and tool.skill == "agents":
            others = [t.name for t in TOOLS.values() if t.skill == "agents" and t.id != tool.id]
            if others:
                why = "also read by " + ", ".join(others)
        out.append(
            {
                "tool": tool.id,
                "name": tool.name,
                "installed": present,
                "level": level,
                "why": why,
                "where": where,
                "shared": tool.id in shared,
            }
        )
    return out


def _target_path(tool: Tool) -> Path:
    assert tool.connection
    return ce.TARGETS[tool.connection].path(Path.home(), config_mod.REPO_ROOT)


def _addon_entry(ident: str, tool: Tool) -> dict[str, Any]:
    connector = connectors.get(ident)
    if connector is None:
        raise EverywhereError(f"connector {ident!r} is gone")
    mcp = connector.mcp or {}
    command = _command_parts(mcp) if mcp.get("command") else ()
    server = ce.ShareServer(
        id=ident,
        command=command or None,
        url=mcp.get("url"),
        env_names=tuple(connector.needs),
        bearer_env=None,
    )
    return ce.TARGETS[tool.connection].entry(server)


def _copy_before_write(tool: str, path: Path) -> None:
    folder = _copies_dir()
    try:
        text, _mode = ce._read(path, tool)
    except (ce.ExportError, OSError):
        return
    if text is None:
        return
    moment = datetime.now(UTC)
    copy = folder / f"{tool}-{moment.strftime('%Y%m%dT%H%M%S%f')}.json"
    while copy.exists():
        moment += timedelta(microseconds=1)
        copy = folder / f"{tool}-{moment.strftime('%Y%m%dT%H%M%S%f')}.json"
    fd = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    mine = sorted(folder.glob(f"{tool}-*.json"))
    for old in mine[:-10]:
        old.unlink()


def _set_journal_record(
    journal: dict[str, dict[str, dict[str, Any]]],
    item_id: str,
    tool_id: str,
    record: dict[str, Any] | None,
) -> None:
    if record is None:
        tools = journal.get(item_id)
        if tools is not None:
            tools.pop(tool_id, None)
            if not tools:
                journal.pop(item_id, None)
    else:
        journal.setdefault(item_id, {})[tool_id] = record
    _write_journal(journal)


def _share_one(
    item_id: str,
    tool: Tool,
    journal: dict[str, dict[str, dict[str, Any]]],
    previous_record: dict[str, Any] | None,
) -> dict[str, Any]:
    kind, ident = _parse_item(item_id)
    if not installed(tool):
        return {"tool": tool.id, "state": "refused", "reason": f"{tool.binary!r} is not installed"}
    row = next(row for row in support(item_id) if row["tool"] == tool.id)
    if row["level"] == "Not possible":
        return {"tool": tool.id, "state": "refused", "reason": row["why"]}
    if kind == "connector":
        entry = _addon_entry(ident, tool)
        path = _target_path(tool)
        if not path.parent.exists():
            return {"tool": tool.id, "state": "refused", "reason": f"folder of {path} does not exist"}
        key = ADDON_PREFIX + ident
        old_entry = previous_record["entry"] if previous_record else None
        try:
            text, _mode = ce._read(path, tool.id)
            section = ce._section(ce.TARGETS[tool.connection], ce.TARGETS[tool.connection].parse(text or ""))
        except (ce.ExportError, OSError) as exc:
            return {"tool": tool.id, "state": "failed", "reason": str(exc)}
        current = section.get(key)
        if current is not None:
            if old_entry is None:
                return {"tool": tool.id, "state": "refused", "reason": f"{key} exists and is not ours"}
            if current == entry:
                record = {"path": str(path), "key": key, "entry": entry}
                if previous_record != record:
                    _set_journal_record(journal, item_id, tool.id, record)
                return {"tool": tool.id, "state": "unchanged", "path": str(path)}
            if current != old_entry:
                return {"tool": tool.id, "state": "refused", "reason": f"{key} exists with another value"}
        try:
            _copy_before_write(tool.id, path)
        except OSError as exc:
            return {"tool": tool.id, "state": "failed", "reason": str(exc)}
        record = {"path": str(path), "key": key, "entry": entry}
        _set_journal_record(journal, item_id, tool.id, record)
        ours = {key: old_entry} if old_entry is not None else {}
        changed = ce.change(
            ce.TARGETS[tool.connection], path, put={key: entry}, drop={}, ours=ours
        )
        state = changed["state"]
        if state not in {"created", "updated", "unchanged"}:
            _set_journal_record(journal, item_id, tool.id, previous_record)
            return {"tool": tool.id, "state": state, "reason": changed["reason"]}
        if state == "unchanged":
            return {"tool": tool.id, "state": "unchanged", "path": str(path)}
        return {"tool": tool.id, "state": "shared", "path": str(path)}

    target = tool.skill
    if target is None or target not in market.SUPPORTED_TARGETS:
        return {"tool": tool.id, "state": "refused", "reason": "skill folder is unverified"}
    record = {"path": "", "key": "skill:" + target, "entry": {"name": ident}}
    _set_journal_record(journal, item_id, tool.id, record)
    done = market.share(ident, [target])
    results = done.get("results") or []
    state = results[0].get("state", "failed") if results else "failed"
    if state not in {"shared", "unchanged"}:
        _set_journal_record(journal, item_id, tool.id, previous_record)
        reason = (
            (results[0].get("reason") if results else "")
            or done.get("reason")
            or "skill was not shared"
        )
        return {"tool": tool.id, "state": state, "reason": reason}
    return {"tool": tool.id, "state": "shared" if state == "shared" else "unchanged"}


def _check_tools(tools: Any) -> list[Tool]:
    if not isinstance(tools, list) or not tools:
        raise EverywhereError("tools must be a non-empty list of known tool ids")
    out: list[Tool] = []
    for item in tools:
        if not isinstance(item, str) or item not in TOOLS_BY_ID:
            raise EverywhereError(f"unknown tool {item!r}")
        out.append(TOOLS_BY_ID[item])
    return out


def share(item_id: str, tools: list[str]) -> dict[str, Any]:
    """Share one add-on with the given tools, in order, stopping on failure."""
    _parse_item(item_id)
    requested = _check_tools(tools)
    results: list[dict[str, Any]] = []
    with _PROCESS_LOCK, _journal_lock():
        journal = _read_journal()
        stop = False
        for tool in requested:
            if stop:
                results.append({"tool": tool.id, "state": "not tried", "reason": "stopped after a failure"})
                continue
            previous_record = journal.get(item_id, {}).get(tool.id)
            result = _share_one(item_id, tool, journal, previous_record)
            if result["state"] == "failed":
                stop = True
            results.append(result)
    return {"ok": all(r["state"] in {"shared", "unchanged"} for r in results), "item": item_id, "results": results}


def _unshare_one(
    item_id: str,
    tool: Tool,
    record: dict[str, Any],
    records: dict[str, dict[str, Any]],
    leaving: set[str],
) -> dict[str, Any]:
    kind, ident = _parse_item(item_id)
    if kind == "skill":
        target = tool.skill
        if target is None or target not in market.SUPPORTED_TARGETS:
            return {"tool": tool.id, "state": "refused", "reason": "skill folder is unverified"}
        # Tools that keep it and read the same folder. Those being taken back now go together, so a folder
        # that cannot be removed is not said to be gone from any of them.
        others = [tid for tid in records if tid not in leaving and TOOLS.get(tid) and TOOLS[tid].skill == target]
        if others:
            return {"tool": tool.id, "state": "removed"}
        done = market.unshare(ident, [target])
        results = done.get("results") or []
        state = results[0].get("state", "failed") if results else "failed"
        if state in {"removed", "missing"}:
            return {"tool": tool.id, "state": state}
        reason = (
            (results[0].get("reason") if results else "")
            or done.get("reason")
            or "skill was not removed"
        )
        return {"tool": tool.id, "state": state, "reason": reason}

    path = Path(record["path"])
    try:
        text, mode = ce._read(path, tool.id)
    except (ce.ExportError, OSError) as exc:
        return {"tool": tool.id, "state": "failed", "reason": str(exc)}
    if text is None:
        return {"tool": tool.id, "state": "missing"}
    try:
        data = ce.TARGETS[tool.connection].parse(text)
        section = ce._section(ce.TARGETS[tool.connection], data)
    except ce.ExportError as exc:
        return {"tool": tool.id, "state": "failed", "reason": str(exc)}
    key = record["key"]
    current = section.get(key)
    if current is None:
        return {"tool": tool.id, "state": "missing"}
    if current != record["entry"]:
        return {"tool": tool.id, "state": "failed", "reason": f"{key} changed; refusing to remove it"}
    try:
        _copy_before_write(tool.id, path)
    except OSError as exc:
        return {"tool": tool.id, "state": "failed", "reason": str(exc)}
    changed = ce.change(ce.TARGETS[tool.connection], path, put={}, drop={key: record["entry"]})
    if changed["state"] in {"refused", "failed"}:
        return {"tool": tool.id, "state": "failed", "reason": changed["reason"]}
    del mode
    return {"tool": tool.id, "state": "removed", "path": str(path)}


def unshare(item_id: str, tools: list[str] | None = None) -> dict[str, Any]:
    """Take an add-on back from where the journal says it was put."""
    _parse_item(item_id)
    requested: list[Tool] | None = _check_tools(tools) if tools is not None else None
    results: list[dict[str, Any]] = []
    with _PROCESS_LOCK, _journal_lock():
        journal = _read_journal()
        records = dict(journal.get(item_id, {}))
        targets = requested or [TOOLS_BY_ID[name] for name in list(records)]
        leaving = {tool.id for tool in targets}
        for tool in targets:
            record = records.get(tool.id)
            if record is None:
                results.append({"tool": tool.id, "state": "missing"})
                continue
            result = _unshare_one(item_id, tool, record, records, leaving)
            if result["state"] in {"removed", "missing"}:
                records.pop(tool.id, None)
                _set_journal_record(journal, item_id, tool.id, None)
            results.append(result)
    return {"ok": all(r["state"] in {"removed", "missing"} for r in results), "item": item_id, "results": results}


def shared() -> dict[str, list[str]]:
    """Which journaled add-ons are still in which tools, in TOOLS order."""
    journal = _read_journal()
    wanted = set(TOOLS)
    return {
        item_id: [tool.id for tool in TOOLS.values() if tool.id in tools and tool.id in wanted]
        for item_id, tools in journal.items()
        if tools
    }

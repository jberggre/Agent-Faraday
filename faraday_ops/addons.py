"""One read-only list of every add-on, whatever kind it is."""
from __future__ import annotations

from typing import Any

GROUPS = ("email", "code", "design", "files", "home", "faraday", "yours")
MAX_TEXT = 300
MAX_LIST = 12


def _text(value: Any) -> str:
    return value.strip()[:MAX_TEXT] if isinstance(value, str) else ""


def _list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [_text(item) for item in value[:MAX_LIST] if isinstance(item, str) and item.strip()]


def _safe(source: str, call: Any, default: Any) -> tuple[Any, dict[str, str] | None]:
    try:
        return call(), None
    except Exception as exc:  # noqa: BLE001 - one broken source must not hide the rest
        reason = f"{type(exc).__name__}: {exc}"[:200]
        return default, {"source": source, "reason": reason}


def _rows(source: str, value: Any) -> tuple[list[Any], list[str]]:
    if source == "connectors":
        if isinstance(value, dict):
            return list(value.get("rows") or []), _list(value.get("gone"))
        return [], []
    if isinstance(value, dict):
        return list(value.get("plugins") or []), []
    return list(value) if isinstance(value, (list, tuple)) else [], []


def _details(row: dict[str, Any]) -> dict[str, str]:
    mcp = row.get("mcp") if isinstance(row.get("mcp"), dict) else {}
    url = _text(mcp.get("url"))
    if url:
        command = url
    else:
        program = mcp.get("command")
        parts = list(program) if isinstance(program, (list, tuple)) else [program]
        args = mcp.get("args")
        parts.extend(args if isinstance(args, (list, tuple)) else [])
        command = " ".join(part for part in (_text(item) for item in parts) if part)
    return {
        "command": _text(command),
        "license": _text(row.get("license")),
        "version": _text(row.get("version")),
    }


def _add(items: list[dict[str, Any]], seen: set[str], source: str, row: Any) -> None:
    if not isinstance(row, dict):
        return
    if source == "connectors":
        cid, name = _text(row.get("id")), _text(row.get("name"))
        if not cid or not name:
            return
        kind, item_id = "connector", f"connector:{cid}"
        owner = bool(row.get("owner"))
        builtin = _text(row.get("kind")) == "builtin"
        group = _text(row.get("group"))
        group = group if group in GROUPS else "yours"
        checked = "" if owner or builtin else _text(row.get("checked_at"))
        label = "yours" if owner else "faraday" if builtin else "checked" if checked else "not_started"
        publisher = "You" if owner else "Faraday" if builtin else _text(row.get("publisher"))
        missing = _list(row.get("missing_env"))
        needs = missing or _list(row.get("needs"))
        state = (
            "built_in"
            if builtin
            else "needs_you" if missing else "on" if row.get("enabled") and row.get("installed") else "off"
        )
        summary = _text(row.get("summary"))
        can = _list(row.get("can"))
        leaves = _list(row.get("leaves_computer"))
        details = _details(row)
    elif source == "skills":
        name = _text(row.get("name"))
        if not name:
            return
        kind, item_id = "skill", f"skill:{name}"
        group, label, publisher, checked = "yours", "yours", "You", ""
        state = "needs_you" if bool(row.get("changed")) else "on" if bool(row.get("enabled")) else "off"
        needs = []
        summary = _text(row.get("description") or row.get("summary"))
        can, leaves, details = [], [], {"command": "", "license": "", "version": ""}
    elif source == "plugins":
        name = _text(row.get("name") or row.get("id"))
        if not name:
            return
        kind, item_id = "plugin", f"plugin:{_text(row.get('id')) or name}"
        group, label, publisher, checked = "yours", "yours", "You", ""
        state = "on" if bool(row.get("enabled")) else "off"
        needs = []
        summary = _text(row.get("description") or row.get("summary"))
        can, leaves, details = [], [], {"command": "", "license": "", "version": ""}
    else:
        label, provider = _text(row.get("label")), _text(row.get("provider"))
        if not label or not provider:
            return
        kind, item_id = "account", f"account:{provider}:{label}"
        name, label = label, "yours"
        group, publisher, checked = "email", provider, ""
        state, needs = "on", []
        summary = _text(row.get("summary")) or "An account you have connected"
        can, leaves, details = _list(row.get("reads")), [], {"command": "", "license": "", "version": ""}
    while item_id in seen:
        item_id = f"{item_id}-{len(seen)}"
    seen.add(item_id)
    items.append(
        {
            "id": item_id,
            "kind": kind,
            "name": name,
            "summary": summary,
            "publisher": publisher,
            "group": group,
            "label": label,
            "checked_at": checked,
            "state": state,
            "needs": needs,
            "can": can,
            "leaves_computer": leaves,
            "source": _text(row.get("source")),
            "details": details,
        }
    )


def listing(
    *,
    connectors: Any,
    skills: Any,
    found_skills: Any,
    plugins: Any,
    accounts: Any,
    shared: Any = None,
) -> dict[str, Any]:
    """Join the five read-only sources into one sorted list."""
    problems: list[dict[str, str]] = []
    values: dict[str, Any] = {}
    for source, call in (
        ("connectors", connectors),
        ("skills", skills),
        ("found_skills", found_skills),
        ("plugins", plugins),
        ("accounts", accounts),
    ):
        default = 0 if source == "found_skills" else {} if source == "connectors" else []
        values[source], problem = _safe(source, call, default)
        if problem:
            problems.append(problem)
    try:
        count = int(values["found_skills"])
    except (TypeError, ValueError):
        count = len(values["found_skills"]) if isinstance(values["found_skills"], (list, tuple)) else 0

    gone = _rows("connectors", values["connectors"])[1]
    found = values["connectors"] if isinstance(values["connectors"], dict) else {}
    if _text(found.get("problem")):
        problems.append({"source": "your own connectors", "reason": _text(found["problem"])[:200]})
    if isinstance(values["accounts"], tuple) and len(values["accounts"]) == 2:
        values["accounts"], damaged = values["accounts"]
        problems += [
            {"source": f"account {_text(name)}", "reason": "its saved settings are damaged"} for name in damaged
        ]
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for source in ("connectors", "skills", "plugins", "accounts"):
        for row in _rows(source, values[source])[0]:
            _add(items, seen, source, row)
    order = {group: index for index, group in enumerate(GROUPS)}
    items.sort(key=lambda item: (order[item["group"]], item["name"].lower(), item["id"]))
    if shared is not None:
        shared_map, problem = _safe("sharing", shared, {})
        if problem:
            problems.append(problem)
        if not isinstance(shared_map, dict):
            shared_map = {}
        for item in items:
            names = shared_map.get(item["id"])
            item["shared_with"] = list(names) if isinstance(names, (list, tuple)) else []
    return {
        "ok": True,
        "items": items,
        "found_skills": count,
        "gone": gone,
        "changed": _list(found.get("changed")),
        "problems": problems,
    }


def counts(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Return total, by_kind, and by_state counts for normalized add-on items."""
    by_kind: dict[str, int] = {}
    by_state: dict[str, int] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = _text(item.get("kind")) or "unknown"
        state = _text(item.get("state")) or "unknown"
        by_kind[kind] = by_kind.get(kind, 0) + 1
        by_state[state] = by_state.get(state, 0) + 1
    return {"total": len(items), "by_kind": by_kind, "by_state": by_state}


def _default_connectors() -> dict[str, Any]:
    from . import connectors as connectors_mod

    return {
        "rows": connectors_mod.rows(),
        "gone": connectors_mod.gone(),
        "changed": connectors_mod.changed(),
        "problem": connectors_mod.owner_file_error(),
    }


def _default_skills() -> list[dict[str, Any]]:
    from . import market as market_mod

    return market_mod.installed()


def _default_found_skills() -> int:
    from .control import api

    return api.found_skills()


def _default_plugins(workbench: Any = None) -> list[dict[str, Any]]:
    service = getattr(workbench, "plugin_registry", None) if workbench is not None else None
    if service is None:
        from .workbench.plugins import PluginRegistry

        service = PluginRegistry()
    result = service.list()
    return list(result.get("plugins") or []) if isinstance(result, dict) else []


def _default_accounts() -> Any:
    from . import accounts as accounts_mod

    return accounts_mod.store.scan()


def _default_shared() -> dict[str, list[str]]:
    from . import everywhere as everywhere_mod

    tools_map = everywhere_mod.TOOLS
    return {
        item_id: [tools_map[tid].name if tid in tools_map else str(tid) for tid in tool_ids]
        for item_id, tool_ids in everywhere_mod.shared().items()
    }


def catalog(
    cfg: dict[str, Any] | None = None,
    *,
    workbench: Any = None,
    include_shared: bool = True,
    include_tools: bool = False,
    connectors_fn: Any = None,
    skills_fn: Any = None,
    found_skills_fn: Any = None,
    plugins_fn: Any = None,
    accounts_fn: Any = None,
    shared_fn: Any = None,
    tools_fn: Any = None,
) -> dict[str, Any]:
    """Return the normalized integration catalog across connectors, skills, plugins, and accounts."""
    del cfg  # Reserved for caller config overrides; underlying stores resolve lazily.
    result = listing(
        connectors=connectors_fn or _default_connectors,
        skills=skills_fn or _default_skills,
        found_skills=found_skills_fn or _default_found_skills,
        plugins=plugins_fn or (lambda: _default_plugins(workbench)),
        accounts=accounts_fn or _default_accounts,
        shared=(shared_fn or _default_shared) if include_shared else None,
    )
    result["counts"] = counts(result["items"])
    if include_tools:
        if tools_fn is None:
            from . import tool_addons as tool_addons_mod

            tools_fn = tool_addons_mod.installed
        tools_rows, problem = _safe("tool_addons", tools_fn, [])
        if problem:
            result["problems"].append(problem)
        result["tool_addons"] = list(tools_rows) if isinstance(tools_rows, (list, tuple)) else []
    return result

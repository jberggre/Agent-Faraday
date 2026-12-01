"""The connector catalog and its one-click install.

A connector is data. `builtin` names something Faraday already has; `mcp` and
`skill` install a local plugin pack under `~/.faraday/plugins/<id>`, which the
existing plugin registry validates and the owner enables as a second action.

Nothing here reads a credential, writes a secret, edits `config/`, or starts a
server. A connector whose `needs` are not present is reported as `needs_setup`
and the exact environment variable names are returned — the value is never part
of a response.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from . import config as config_mod
from . import paths as paths_mod

CATALOG = config_mod.REPO_ROOT / "config" / "connectors.yaml"
ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,40}$")
VERSION = "0.1.0"
ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
ENV_BLOCKED = ("LD_", "DYLD_", "PYTHON", "GIT_")
SHELLS = {
    "sh", "bash", "zsh", "dash", "fish", "cmd", "powershell", "pwsh",
    "env", "sudo", "doas", "pkexec",
}
SECRET_ARG_RE = re.compile(
    r"(?i)(?:\b[A-Za-z_][A-Za-z0-9_]*=|[\"']?(?:api[_-]?key|token|secret|password|credential|private[_-]?key)[\"']?\s*[:=]\s*[\"']?\S+"
    r"|--?(?:api[_-]?key|token|secret|password|credential|private[_-]?key)(?:\s|=|$)"
    r"|\b(?:bearer|basic)\s+|\b(?:sk|pk|gh[pousr]|xox[baprs]|glpat|ya29|eyJ)[-_][A-Za-z0-9_./+-]{12,}\b)"
)
_OWNER_LOCK = threading.RLock()
_OWNER_ERROR = ""


@dataclass
class Connector:
    id: str
    name: str
    kind: str
    summary: str = ""
    detail: str = ""
    needs: tuple[str, ...] = ()
    mcp: dict[str, Any] | None = None
    owner: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "summary": self.summary,
            "detail": self.detail,
            "needs": list(self.needs),
            "mcp": dict(self.mcp or {}),
            "owner": self.owner,
        }


class ConnectorError(ValueError):
    """A connector declaration was invalid or could not be saved safely."""


def _text(value: Any) -> str:
    return str(value or "").strip()


def owner_catalog_path() -> Path:
    return paths_mod.home() / "connectors.yaml"


def owner_file_error() -> str:
    return _OWNER_ERROR


def _read_shipped(target: Path) -> list[Connector]:
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    rows = raw.get("connectors") if isinstance(raw, dict) else None
    out: list[Connector] = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        cid = _text(item.get("id"))
        if not ID_RE.match(cid):
            continue
        kind = _text(item.get("kind")) or "builtin"
        if kind not in {"builtin", "mcp", "skill"}:
            continue
        needs = item.get("needs") or []
        out.append(
            Connector(
                id=cid,
                name=_text(item.get("name")) or cid,
                kind=kind,
                summary=_text(item.get("summary")),
                detail=_text(item.get("detail")),
                needs=tuple(str(name) for name in needs if str(name).strip()),
                mcp=item.get("mcp") if isinstance(item.get("mcp"), dict) else None,
            )
        )
    return out


def _validate_env_name(name: Any) -> str:
    value = str(name or "").strip()
    if not ENV_RE.fullmatch(value) or value in {"PATH", "IFS", "ENV", "BASH_ENV", "NODE_OPTIONS"} or any(
        value.startswith(prefix) for prefix in ENV_BLOCKED
    ):
        raise ConnectorError(
            f"unsafe environment name {value!r}; use a regular application credential name"
        )
    return value


def validate_env_name(name: Any) -> str:
    """Validate a declared connector variable without ever reading its value."""
    return _validate_env_name(name)


def _checked_text(value: Any, label: str, limit: int, *, required: bool = False) -> str:
    if not isinstance(value, str):
        raise ConnectorError(f"{label} must be text")
    text = value.strip()
    if (required and not text) or len(text) > limit:
        raise ConnectorError(f"{label} must be {'non-empty and ' if required else ''}at most {limit} characters")
    if any(unicodedata.category(char) == "Cc" for char in text):
        raise ConnectorError(f"{label} must not contain control characters")
    return text


def _clean_entry(
    name: Any,
    *,
    command: Any = None,
    args: Any = None,
    needs: Any = None,
    summary: Any = "",
    url: Any = None,
) -> tuple[str, str, dict[str, Any], list[str], str]:
    label = _checked_text(name, "name", 80, required=True)
    if "freebuff" in label.lower():
        raise ConnectorError("that name is reserved")
    detail = _checked_text(summary, "summary", 500)
    env_names = needs if needs is not None else []
    if not isinstance(env_names, (list, tuple)) or len(env_names) > 64:
        raise ConnectorError("environment names must be a list of at most 64 names")
    clean_needs: list[str] = []
    for env_name in env_names:
        safe_name = _validate_env_name(env_name)
        if safe_name in clean_needs:
            raise ConnectorError(f"duplicate environment name {safe_name}")
        clean_needs.append(safe_name)

    if url is not None:
        remote = _checked_text(url, "url", 2048, required=True)
        try:
            parsed = urlsplit(remote)
            port = parsed.port
            hostname = parsed.hostname
        except ValueError as exc:
            raise ConnectorError("url must be a valid https URL") from exc
        if (
            parsed.scheme != "https"
            or not hostname
            or (port is not None and port == 0)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            raise ConnectorError("url must be an https URL without credentials or a fragment")
        if "freebuff" in remote.lower():
            raise ConnectorError("paths with that name are reserved")
        if command is not None or args:
            raise ConnectorError("choose either --command/--arg or --url")
        server = {"url": remote}
    else:
        program = _checked_text(command, "command", 512, required=True)
        executable = program.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if executable.endswith(".exe"):
            executable = executable[:-4]
        if executable in SHELLS:
            raise ConnectorError("shell and privilege-launching commands are not allowed")
        if "freebuff" in program.lower():
            raise ConnectorError("that executable path is reserved")
        if args is None:
            args = []
        if not isinstance(args, (list, tuple)) or len(args) > 64:
            raise ConnectorError("arguments must be a list of at most 64 values")
        clean_args = []
        total = 0
        for arg in args:
            text = _checked_text(arg, "argument", 1024)
            if SECRET_ARG_RE.search(text):
                raise ConnectorError(
                    "arguments must not contain NAME=value or secret-like values; "
                    "declare the environment name with --env and use the existing secret entry"
                )
            if "freebuff" in text.lower():
                raise ConnectorError("paths with that name are reserved")
            total += len(text)
            clean_args.append(text)
        if total > 8192:
            raise ConnectorError("combined arguments must be at most 8192 characters")
        server = {"command": [program, *clean_args]}
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
    if slug and not slug[0].isalpha():
        slug = f"connector-{slug}"
    if len(slug) > 41:
        slug = slug[:41].rstrip("-")
    if not ID_RE.fullmatch(slug):
        raise ConnectorError("name must produce an id with 2-41 lowercase letters, digits or hyphens")
    return slug, label, server, clean_needs, detail


def _load_owner_file(target: Path, shipped_ids: set[str]) -> list[Connector]:
    global _OWNER_ERROR
    if not target.exists() and not target.is_symlink():
        _OWNER_ERROR = ""
        return []
    if target.is_symlink():
        _OWNER_ERROR = "owner connector file is a symlink; refusing to read it"
        return []
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        _OWNER_ERROR = "owner connector file could not be read or contains invalid YAML"
        return []
    rows = raw.get("connectors") if isinstance(raw, dict) else None
    if not isinstance(rows, list) or len(rows) > 50:
        _OWNER_ERROR = "owner connector file must contain at most 50 connector entries"
        return []
    out: list[Connector] = []
    seen: set[str] = set()
    try:
        for item in rows:
            if not isinstance(item, dict):
                raise ConnectorError("each entry must be an object")
            cid = _text(item.get("id"))
            if not ID_RE.fullmatch(cid) or cid in shipped_ids or cid in seen:
                raise ConnectorError(f"invalid or reserved owner id {cid!r}")
            if _text(item.get("kind")) != "mcp":
                raise ConnectorError("owner connectors must use kind mcp")
            mcp = item.get("mcp")
            if not isinstance(mcp, dict):
                raise ConnectorError("mcp must be an object")
            if "url" in mcp:
                if set(mcp) != {"url"}:
                    raise ConnectorError("remote mcp entries may contain only url")
                slug, name, server, needs, summary = _clean_entry(
                    item.get("name"), summary=item.get("summary", ""),
                    needs=item.get("needs") or [], url=mcp.get("url"),
                )
            else:
                if set(mcp) != {"command"}:
                    raise ConnectorError("local mcp entries may contain only command")
                command = mcp.get("command")
                if not isinstance(command, list) or not command:
                    raise ConnectorError("mcp.command must be a non-empty program list")
                slug, name, server, needs, summary = _clean_entry(
                    item.get("name"), command=command[0], args=command[1:],
                    summary=item.get("summary", ""), needs=item.get("needs") or [],
                )
            if slug != cid:
                raise ConnectorError(f"owner id {cid!r} does not match its name")
            detail = _checked_text(item.get("detail", ""), "detail", 2000)
            out.append(
                Connector(
                    id=cid, name=name, kind="mcp", summary=summary, detail=detail,
                    needs=tuple(needs), mcp=server, owner=True,
                )
            )
            seen.add(cid)
    except ConnectorError as exc:
        _OWNER_ERROR = f"owner connector file is invalid: {exc}"
        return []
    _OWNER_ERROR = ""
    return out


def load(
    path: str | os.PathLike[str] | None = None,
    *,
    owner_path: str | os.PathLike[str] | None = None,
) -> list[Connector]:
    target = Path(path) if path else CATALOG
    shipped = _read_shipped(target)
    if path is not None and owner_path is None:
        return shipped
    own = Path(owner_path) if owner_path is not None else owner_catalog_path()
    owners = _load_owner_file(own, {row.id for row in shipped})
    return shipped + owners


def get(
    connector_id: str,
    *,
    path: str | os.PathLike[str] | None = None,
    owner_path: str | os.PathLike[str] | None = None,
) -> Connector | None:
    wanted = _text(connector_id).lower()
    for row in load(path, owner_path=owner_path):
        if row.id == wanted:
            return row
    return None


def plugins_dir() -> Path:
    return paths_mod.workbench_plugins_dir()


def install_dir(connector_id: str) -> Path:
    return plugins_dir() / connector_id


def is_installed(connector_id: str) -> bool:
    return (install_dir(connector_id) / "plugin.json").is_file()


def missing_env(connector: Connector, environ: dict[str, str] | None = None) -> list[str]:
    env = environ if environ is not None else os.environ
    return [name for name in connector.needs if not _text(env.get(name))]


def rows(
    *,
    path: str | os.PathLike[str] | None = None,
    owner_path: str | os.PathLike[str] | None = None,
    environ: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    out = []
    for connector in load(path, owner_path=owner_path):
        missing = missing_env(connector, environ)
        installed = connector.kind == "builtin" or is_installed(connector.id)
        state = "ready" if installed and not missing else "installed" if installed else "available"
        if missing and connector.kind != "builtin":
            state = "needs_setup" if installed else "available"
        out.append(
            {
                **connector.as_dict(),
                "installed": installed,
                "missing_env": missing,
                "state": state,
                "can_install": connector.kind in {"mcp", "skill"},
                "enabled": enabled(connector),
                "owner_label": "yours" if connector.owner else "",
            }
        )
    return out


def _manifest(connector: Connector) -> dict[str, Any]:
    kind = "mcp" if connector.kind == "mcp" else "skill"
    entry = "connector.json" if connector.kind == "mcp" else "connector.md"
    permissions = ["network"] if connector.kind == "mcp" else []
    return {
        "id": connector.id,
        "name": connector.name,
        "version": VERSION,
        "kind": kind,
        "entrypoint": entry,
        "description": connector.summary,
        "permissions": permissions,
    }


def install(
    connector_id: str,
    *,
    path: str | os.PathLike[str] | None = None,
    owner_path: str | os.PathLike[str] | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Write the plugin pack. Returns `installed_disabled`, never "enabled"."""
    connector = get(connector_id, path=path, owner_path=owner_path)
    if connector is None:
        return {"ok": False, "reason": f"unknown connector {connector_id!r}", "status": 404}
    if connector.kind == "builtin":
        return {
            "ok": True,
            "id": connector.id,
            "state": "ready",
            "status": "already_available",
            "detail": connector.detail,
        }
    missing = missing_env(connector, environ)
    target = install_dir(connector.id)
    target.mkdir(parents=True, exist_ok=True)
    manifest = _manifest(connector)
    (target / "plugin.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    if connector.kind == "mcp":
        (target / "connector.json").write_text(
            json.dumps(
                {
                    "id": connector.id,
                    "server": connector.mcp or {},
                    "needs": list(connector.needs),
                    "note": "Turn it on with `faraday connectors enable` or in the App.",
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    else:
        (target / "connector.md").write_text(
            f"# {connector.name}\n\n{connector.summary}\n\n{connector.detail}\n",
            encoding="utf-8",
        )
    return {
        "ok": True,
        "id": connector.id,
        "state": "needs_setup" if missing else "installed_disabled",
        "status": "installed_disabled",
        "missing_env": missing,
        "path": str(target),
        "next": (
            "Set the listed environment variables, then turn it on."
            if missing
            else "Turn it on when you want runs to use it."
        ),
    }


def _catalog_record(connector: Connector) -> dict[str, Any]:
    return {
        "id": connector.id,
        "name": connector.name,
        "kind": connector.kind,
        "summary": connector.summary,
        "detail": connector.detail,
        "needs": list(connector.needs),
        "mcp": dict(connector.mcp or {}),
    }


def _write_owner(rows: list[Connector], target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.is_symlink():
        raise ConnectorError("owner connector file is a symlink; refusing to write it")
    data = yaml.safe_dump(
        {"connectors": [_catalog_record(row) for row in rows]},
        sort_keys=False,
        allow_unicode=True,
    )
    fd, temporary = tempfile.mkstemp(
        prefix=".connectors-", suffix=".tmp", dir=target.parent
    )
    try:
        os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if target.is_symlink():
            raise ConnectorError("owner connector file is a symlink; refusing to write it")
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def add(
    name: str,
    *,
    command: str | None = None,
    args: list[str] | tuple[str, ...] | None = None,
    needs: list[str] | tuple[str, ...] | None = None,
    summary: str = "",
    url: str | None = None,
    owner_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    cid, label, server, env_names, summary_text = _clean_entry(
        name, command=command, args=args, needs=needs, summary=summary, url=url
    )
    target = Path(owner_path) if owner_path is not None else owner_catalog_path()
    with _OWNER_LOCK:
        shipped = _read_shipped(CATALOG)
        if cid in {row.id for row in shipped}:
            raise ConnectorError(f"connector id {cid!r} is shipped and cannot be replaced")
        owners = _load_owner_file(target, {row.id for row in shipped})
        if _OWNER_ERROR:
            raise ConnectorError(_OWNER_ERROR)
        if any(row.id == cid for row in owners):
            raise ConnectorError(f"owner connector {cid!r} already exists")
        if len(owners) >= 50:
            raise ConnectorError("at most 50 owner connectors are allowed")
        connector = Connector(
            id=cid,
            name=label,
            kind="mcp",
            summary=summary_text,
            needs=tuple(env_names),
            mcp=server,
            owner=True,
        )
        _write_owner([*owners, connector], target)
    return {"ok": True, **connector.as_dict()}


def remove(
    connector_id: str,
    *,
    owner_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    wanted = _text(connector_id).lower()
    if not ID_RE.fullmatch(wanted):
        raise ConnectorError("id must be a valid connector slug")
    target = Path(owner_path) if owner_path is not None else owner_catalog_path()
    with _OWNER_LOCK:
        shipped = _read_shipped(CATALOG)
        if wanted in {row.id for row in shipped}:
            raise ConnectorError("shipped connectors cannot be removed")
        owners = _load_owner_file(target, {row.id for row in shipped})
        if _OWNER_ERROR:
            raise ConnectorError(_OWNER_ERROR)
        kept = [row for row in owners if row.id != wanted]
        if len(kept) == len(owners):
            raise ConnectorError(f"unknown owner connector {wanted!r}")
        _write_owner(kept, target)
    if owner_path is None:
        disable(wanted)
    return {"ok": True, "id": wanted, "removed": True}


# -- turning one on -----------------------------------------------------------

TOOL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
MAX_TOOLS_SHOWN = 40


def state_path() -> Path:
    return paths_mod.home() / "connectors-enabled.json"


def _pin(connector: Connector) -> str:
    """What the owner turned on. A changed program, address or variable is a new decision."""
    said = json.dumps([connector.mcp or {}, list(connector.needs)], sort_keys=True)
    return hashlib.sha256(said.encode("utf-8")).hexdigest()


def _state() -> dict[str, dict[str, Any]]:
    target = state_path()
    if target.is_symlink():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


def _write_state(state: dict[str, dict[str, Any]]) -> None:
    target = state_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise ConnectorError("the connector state file is a symlink; refusing to write it")
    fd, temporary = tempfile.mkstemp(prefix=".connectors-", suffix=".tmp", dir=target.parent)
    try:
        os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, sort_keys=True)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def enabled(connector: Connector) -> bool:
    return connector.kind == "mcp" and _state().get(connector.id, {}).get("pin") == _pin(connector)


def launch(connector: Connector, environ: dict[str, str] | None = None) -> tuple[list[str], str]:
    """(command, url). Only the variables a connector declares are filled in."""
    env = environ if environ is not None else os.environ
    mcp = connector.mcp or {}
    url = _text(mcp.get("url"))
    if url:
        return [], url
    command = mcp.get("command")
    parts = [command] if isinstance(command, str) else list(command or [])
    parts = [str(part) for part in [*parts, *(mcp.get("args") or [])]]
    for name in connector.needs:
        parts = [part.replace("${" + name + "}", _text(env.get(name))) for part in parts]
    if not parts or not parts[0]:
        raise ConnectorError(f"connector {connector.id!r} has no command or address")
    return parts, ""


def active(environ: dict[str, str] | None = None) -> list[Connector]:
    """Connectors the owner turned on, unchanged since, with everything they need."""
    state = _state()
    if not state:
        return []
    return [
        row
        for row in load()
        if row.id in state and is_installed(row.id) and enabled(row) and not missing_env(row, environ)
    ]


def enable(connector_id: str, manager: Any) -> dict[str, Any]:
    """Start it once, list its tools, and only then leave it on."""
    connector = get(connector_id)
    if connector is None or connector.kind != "mcp":
        raise ConnectorError(f"unknown connector {_text(connector_id)!r}")
    if not is_installed(connector.id):
        raise ConnectorError("install it first")
    missing = missing_env(connector)
    if missing:
        raise ConnectorError(f"it still needs {', '.join(missing)}")
    launch(connector)
    with _OWNER_LOCK:
        state = _state()
        state[connector.id] = {"pin": _pin(connector), "tools": []}
        _write_state(state)
    try:
        found = manager.tools(connector.id, refresh=True)["tools"]
    except Exception as exc:  # noqa: BLE001 - whatever a program does wrong, it stays off
        disable(connector.id)
        raise ConnectorError(f"it did not start: {getattr(exc, 'message', exc)}"[:500]) from None
    shown = []
    for tool in found[:MAX_TOOLS_SHOWN]:
        name = str(tool.get("remote") or "")
        fields = (tool.get("input_schema") or {}).get("properties") or {}
        # Names only, and only plain ones: this text is put in front of the model.
        if TOOL_NAME.fullmatch(name):
            plain = [str(f) for f in fields if TOOL_NAME.fullmatch(str(f))][:12]
            shown.append(f"{connector.id}.{name}({', '.join(plain)})")
    with _OWNER_LOCK:
        state = _state()
        state[connector.id] = {"pin": _pin(connector), "tools": shown}
        _write_state(state)
    return {"ok": True, "id": connector.id, "enabled": True, "tools": shown}


def disable(connector_id: str) -> dict[str, Any]:
    with _OWNER_LOCK:
        state = _state()
        was = state.pop(_text(connector_id).lower(), None) is not None
        if was:
            _write_state(state)
    return {"ok": True, "id": _text(connector_id).lower(), "enabled": False}


def prompt_lines() -> list[str]:
    """The connected services' tools, for a run that may use them."""
    state = _state()
    lines = [tool for row in active() for tool in state.get(row.id, {}).get("tools", [])]
    return [str(line) for line in lines[: MAX_TOOLS_SHOWN * 2]]

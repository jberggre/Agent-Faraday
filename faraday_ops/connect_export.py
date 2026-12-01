"""Project Faraday's shareable MCP servers into other tools' config files.

The registry (`config/mcp_servers.yaml`, loaded by `workbench.mcp`) stays the
single source. Only servers with `share: true` are projected, and only
environment-variable *names* travel: every target references a variable by name
(`${NAME}` or `{env:NAME}`), never by value.

Ownership: an entry is Faraday's only if its key starts with `faraday-`. Entries
with any other key are never read as managed, never modified and never deleted.
Add-on entries use `faraday-addon-` and are managed by `everywhere`, never by the
plain export plan/apply/check.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import yamlsection
from .workbench.mcp import McpError, McpManager

PREFIX = "faraday-"
ADDON_PREFIX = "faraday-addon-"
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class ExportError(RuntimeError):
    pass


@dataclass(frozen=True)
class ShareServer:
    id: str
    command: tuple[str, ...] | None
    url: str | None
    env_names: tuple[str, ...]
    bearer_env: str | None


# -- registry -> neutral model ------------------------------------------------
def _absolute(part: str, base: Path, *, must_exist: bool) -> str:
    """Make a relative path (either slash style) absolute; bare names stay."""
    text = part.replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:/", text) or "/" not in text:
        return part
    candidate = base / text
    if must_exist and not candidate.exists():
        return part
    return os.path.normpath(candidate)


def shareable(
    registry_path: Path | None = None, *, cfg: dict | None = None
) -> list[ShareServer]:
    """Servers marked `share: true`, read through `McpManager._load`.

    `cfg` is accepted for callers that already hold the loaded config; the
    registry location is not read from it.
    """
    del cfg
    repo = Path(config_mod.REPO_ROOT)
    manager = McpManager(
        config_path=Path(registry_path) if registry_path else None, repo_root=repo
    )
    try:
        servers = manager._load()
    except McpError as exc:
        raise ExportError(exc.message) from exc
    out: list[ShareServer] = []
    for server in servers.values():
        if not server.share:
            continue
        if server.env_literal_keys:
            keys = ", ".join(server.env_literal_keys)
            raise ExportError(
                f"{server.id}: env holds a literal value for {keys}; "
                "use env_names (or a ${NAME} reference) so no secret is exported"
            )
        command: tuple[str, ...] | None = None
        if not server.url and server.command:
            raw_head = sys.executable if server.command[0] == "{python}" else server.command[0]
            head = _absolute(raw_head, repo, must_exist=False)
            rest = tuple(
                _absolute(arg, server.cwd, must_exist=True) for arg in server.command[1:]
            )
            command = (head, *rest)
        out.append(
            ShareServer(
                id=server.id,
                command=command,
                url=server.url or None,
                env_names=tuple(server.env_names),
                bearer_env=server.bearer_env or None,
            )
        )
    return out


# -- targets ------------------------------------------------------------------
Entry = Callable[[ShareServer], dict[str, Any]]


def _claude_like(ref: str, *, copilot: bool) -> Entry:
    def build(s: ShareServer) -> dict[str, Any]:
        if s.url:
            entry: dict[str, Any] = {"type": "http", "url": s.url}
            if s.bearer_env:
                entry["headers"] = {"Authorization": f"Bearer {ref % s.bearer_env}"}
        else:
            assert s.command
            entry = {"command": s.command[0], "args": list(s.command[1:])}
            if copilot:
                entry = {"type": "local", **entry}
            if s.env_names:
                entry["env"] = {n: ref % n for n in s.env_names}
        if copilot:
            entry["tools"] = ["*"]
        return entry

    return build


def _url_keyed(url_key: str, *, typed: bool = False) -> Entry:
    """Tools that share the stdio shape and differ only in how a remote URL is named."""
    build_local = _claude_like("${%s}", copilot=False)

    def build(s: ShareServer) -> dict[str, Any]:
        if not s.url:
            return build_local(s)
        entry: dict[str, Any] = {url_key: s.url}
        if typed:
            entry["type"] = "http"
        if s.bearer_env:
            entry["headers"] = {"Authorization": f"Bearer ${{{s.bearer_env}}}"}
        return entry

    return build


def _opencode_entry(s: ShareServer) -> dict[str, Any]:
    if s.url:
        entry: dict[str, Any] = {"type": "remote", "url": s.url}
        if s.bearer_env:
            entry["headers"] = {"Authorization": f"Bearer {{env:{s.bearer_env}}}"}
        return entry
    assert s.command
    entry = {"type": "local", "command": list(s.command)}
    if s.env_names:
        entry["environment"] = {n: f"{{env:{n}}}" for n in s.env_names}
    return entry


@dataclass(frozen=True)
class Target:
    name: str
    key: str
    _path: Callable[[Path, Path], Path]
    _entry: Entry
    # Checked only once the owner has connected it: a tool that is merely
    # installed has a config file too, and that is not drift.
    opt_in: bool = False
    yaml: bool = False

    def path(self, home: Path, repo: Path) -> Path:
        return self._path(home, repo)

    def entry(self, server: ShareServer) -> dict[str, Any]:
        return self._entry(server)

    def read_managed(self, existing: str) -> set[str]:
        section = _section(self, self.parse(existing))
        return {k for k in section if str(k).startswith(PREFIX) and not k.startswith(ADDON_PREFIX)}

    def parse(self, text: str) -> dict[str, Any]:
        if not self.yaml:
            return _parse(text, self.name)
        try:
            return yamlsection.load(text)
        except yamlsection.YamlSectionError as exc:
            raise ExportError(f"{self.name}: existing config is {exc}") from exc

    def write(self, existing: str, data: dict[str, Any], section: dict[str, Any]) -> str:
        """The whole file with its section replaced. A YAML file keeps every line it can."""
        if not self.yaml:
            new = dict(data)
            if section or self.key in data:
                new[self.key] = section
            return json.dumps(new, indent=2, ensure_ascii=False) + "\n"
        try:
            return yamlsection.change(existing, self.key, section)
        except yamlsection.YamlSectionError as exc:
            raise ExportError(f"{self.name}: {exc}") from exc

    def render(self, existing: str, servers: list[ShareServer]) -> str:
        return _plan(self, existing, servers)[0]


def _opencode_path(home: Path, repo: Path) -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(xdg) if xdg and os.path.isabs(xdg) else home / ".config"
    return base / "opencode" / "opencode.json"


TARGETS: dict[str, Target] = {
    "claude": Target(
        "claude",
        "mcpServers",
        lambda home, repo: home / ".claude.json",
        _claude_like("${%s}", copilot=False),
    ),
    "copilot": Target(
        "copilot",
        "mcpServers",
        lambda home, repo: home / ".copilot" / "mcp-config.json",
        _claude_like("${%s}", copilot=True),
    ),
    "opencode": Target("opencode", "mcp", _opencode_path, _opencode_entry),
    # Measured 2026-11-30 with each tool's own `mcp add` in a scratch HOME. Antigravity's
    # remote key is from its documentation; the stdio shape and path were measured.
    "gemini": Target(
        "gemini",
        "mcpServers",
        lambda home, repo: home / ".gemini" / "settings.json",
        _url_keyed("url", typed=True),
        opt_in=True,
    ),
    "qwen": Target(
        "qwen",
        "mcpServers",
        lambda home, repo: home / ".qwen" / "settings.json",
        _url_keyed("httpUrl"),
        opt_in=True,
    ),
    "antigravity": Target(
        "antigravity",
        "mcpServers",
        lambda home, repo: home / ".gemini" / "config" / "mcp_config.json",
        _url_keyed("serverUrl"),
        opt_in=True,
    ),
    # Nous Research's Hermes Agent: YAML with the owner's comments, so only Faraday's lines change.
    "hermes": Target(
        "hermes",
        "mcp_servers",
        lambda home, repo: home / ".hermes" / "config.yaml",
        _url_keyed("url"),
        opt_in=True,
        yaml=True,
    ),
}


# -- rendering ----------------------------------------------------------------
def _parse(text: str, label: str) -> dict[str, Any]:
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ExportError(f"{label}: existing config is not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise ExportError(f"{label}: existing config is not a JSON object")
    return data


def _section(target: Target, data: dict[str, Any]) -> dict[str, Any]:
    section = data.get(target.key) or {} if target.yaml else data.get(target.key, {})
    if not isinstance(section, dict):
        raise ExportError(f"{target.name}: {target.key!r} is not a {'mapping' if target.yaml else 'JSON object'}")
    return section


def _plan(
    target: Target, existing: str, servers: list[ShareServer]
) -> tuple[str, list[str], list[str], list[dict[str, str]]]:
    data = target.parse(existing)
    section = _section(target, data)
    desired: dict[str, dict[str, Any]] = {}
    skipped: list[dict[str, str]] = []
    for s in servers:
        names = [*s.env_names, *([s.bearer_env] if s.bearer_env else [])]
        bad = [n for n in names if not _ENV_NAME.fullmatch(n)]
        if bad:
            skipped.append(
                {"id": s.id, "reason": "environment variable name cannot be referenced"}
            )
        elif not s.url and not s.command:
            skipped.append({"id": s.id, "reason": "no command or url"})
        else:
            desired[PREFIX + s.id] = target.entry(s)
    managed = {k for k in section if str(k).startswith(PREFIX) and not k.startswith(ADDON_PREFIX)}
    removed = sorted(managed - desired.keys())
    added = [k for k in desired if k not in section]
    new_section = {k: v for k, v in section.items() if k not in removed}
    for key, entry in desired.items():
        new_section[key] = entry
    if new_section == section:
        return existing, [], [], skipped
    return (
        target.write(existing, data, new_section),
        [k.removeprefix(PREFIX) for k in added],
        [k.removeprefix(PREFIX) for k in removed],
        skipped,
    )


# -- file operations ----------------------------------------------------------
def _read(path: Path, label: str) -> tuple[str | None, int | None]:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None, None
    if stat.S_ISLNK(st.st_mode):
        raise ExportError(f"{label}: {path} is a symlink; refusing to write through it")
    if not stat.S_ISREG(st.st_mode):
        raise ExportError(f"{label}: {path} is not a regular file")
    try:
        return path.read_text(encoding="utf-8"), stat.S_IMODE(st.st_mode)
    except (OSError, UnicodeDecodeError) as exc:
        raise ExportError(f"{label}: cannot read {path}: {exc}") from exc


def _put(path: Path, text: str, mode: int | None, expected_text: str | None) -> None:
    """Write through a temp file, re-checking the target just before replacing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, mode if mode is not None else 0o600)
        existing, _m = _read(path, path.name)
        if existing != expected_text:
            raise ExportError(f"{path}: changed between reading and writing")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def apply(target: Target, path: Path, servers: list[ShareServer]) -> dict[str, Any]:
    path = Path(path)
    existing, mode = _read(path, target.name)
    text, added, removed, skipped = _plan(target, existing or "", servers)
    result: dict[str, Any] = {
        "path": str(path),
        "state": "unchanged",
        "added": added,
        "removed": removed,
        "skipped": skipped,
    }
    if existing is not None and text == existing:
        return result
    if existing is None and not text.strip():
        return result  # nothing to project; do not create an empty file
    _put(path, text, mode, existing)
    result["state"] = "created" if existing is None else "updated"
    return result


def check(target: Target, path: Path, servers: list[ShareServer]) -> str:
    """`ok`, `stale` or `missing`. Reads only; creates nothing."""
    existing, _ = _read(Path(path), target.name)
    text, added, _removed, _skipped = _plan(target, existing or "", servers)
    if text == (existing or ""):
        return "ok"
    if existing is None:
        return "missing"
    return "missing" if added else "stale"


def in_use(target: Target, path: Path) -> bool:
    """Should an unnamed check look at this tool? Reads only."""
    if not target.opt_in:
        return True
    try:
        existing, _ = _read(Path(path), target.name)
        return bool(existing) and bool(target.read_managed(existing))
    except ExportError:
        return True


def change(
    target: Target,
    path: Path,
    *,
    put: dict[str, dict[str, Any]],
    drop: dict[str, dict[str, Any]],
    ours: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Change only named keys, refusing conflicts and mid-write edits."""
    path = Path(path)
    result: dict[str, Any] = {
        "path": str(path), "state": "unchanged", "reason": "", "before": None,
    }
    try:
        existing, mode = _read(path, target.name)
    except (ExportError, OSError) as exc:
        return {**result, "state": "refused", "reason": str(exc)}
    result["before"] = existing
    if existing is None and not path.parent.exists():
        return {
            **result,
            "state": "refused",
            "reason": f"{target.name}: folder of {path} does not exist",
        }
    try:
        data = target.parse(existing or "")
        section = _section(target, data)
    except ExportError as exc:
        return {**result, "state": "refused", "reason": str(exc)}

    expected = ours or {}
    for key, entry in put.items():
        current = section.get(key)
        allowed = expected.get(key)
        if current is not None and current != entry and (allowed is None or current != allowed):
            return {
                **result,
                "state": "refused",
                "reason": f"{target.name}: {key} exists with another value",
            }
    for key, entry in drop.items():
        current = section.get(key)
        if current is not None and current != entry:
            return {
                **result,
                "state": "refused",
                "reason": f"{target.name}: {key} changed; refusing to remove it",
            }

    new_section = {k: v for k, v in section.items() if k not in drop}
    for key, entry in put.items():
        new_section[key] = entry
    if new_section == section:
        return result
    try:
        text = target.write(existing or "", data, new_section)
    except ExportError as exc:
        return {**result, "state": "refused", "reason": str(exc)}
    if existing is not None and text == existing:
        return result
    try:
        _put(path, text, mode, existing)
    except (ExportError, OSError) as exc:
        return {**result, "state": "failed", "reason": str(exc)}
    result["state"] = "created" if existing is None else "updated"
    return result

"""The local stdio MCP registry and bounded client manager.

Servers are data in `config/mcp_servers.yaml`: a command, a workspace-relative
cwd, an explicit agent allowlist and read-only tool names. A session is opened
for one operation on a dedicated loop thread, so a hung or crashed server is a
named failure for that operation and cannot take the control service with it.
Tool lists are cached briefly; call results are bounded and environment values
are never returned.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import json
import os
import re
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import agents as agents_mod
from .. import connectors as connectors_mod

try:  # PyYAML is already a Faraday dependency; keep a named failure if it is absent.
    import yaml
except ImportError:  # pragma: no cover - dependency is pinned
    yaml = None


class McpError(RuntimeError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _bounded(value: Any, limit: int = 16_000) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[:limit] + "\n… truncated"


def _text(value: Any) -> str:
    return str(value or "").strip()


@dataclass(frozen=True)
class McpServer:
    id: str
    command: tuple[str, ...]
    cwd: Path
    env_names: tuple[str, ...] = ()
    agents: tuple[str, ...] = ()
    read_only: frozenset[str] = frozenset()
    tools: frozenset[str] = frozenset()
    enabled: bool = True
    timeout_s: float = 10.0
    tool_timeout_s: float = 30.0
    prefix: str = ""
    # A remote server: streamable HTTP at `url`, with an optional bearer token
    # read from the environment variable `bearer_env` (never stored here).
    url: str = ""
    bearer_env: str = ""
    # Opt-in: only servers with `share: true` are projected into other tools'
    # configs (see faraday_ops/connect_export.py). Default is not shared.
    share: bool = False
    # Something the owner connected, not one of Faraday's own servers.
    connector: bool = False
    # Keys of an optional literal `env:` mapping whose value is not a bare
    # `${NAME}` reference. Names only, never values; the exporter refuses these.
    env_literal_keys: tuple[str, ...] = ()

    def canonical(self, remote: str) -> str:
        base = remote.removesuffix("_tool")
        prefix = self.prefix or f"{self.id}."
        return f"{prefix}{base}"


class _Loop:
    """One event loop on one daemon thread, owned by the manager."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def _ensure(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None:
                return self._loop
            loop = asyncio.new_event_loop()

            def run() -> None:
                asyncio.set_event_loop(loop)
                loop.run_forever()

            thread = threading.Thread(target=run, name="workbench-mcp", daemon=True)
            self._loop = loop
            self._thread = thread
            thread.start()
            return loop

    def run(self, coro, timeout_s: float):
        loop = self._ensure()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout=max(0.1, timeout_s))
        except concurrent.futures.TimeoutError as exc:
            future.cancel()
            raise McpError(
                503, "mcp_timeout", "the MCP server did not answer before its timeout"
            ) from exc

    def close(self) -> None:
        with self._lock:
            loop, thread = self._loop, self._thread
            self._loop = None
            self._thread = None
        if loop is None:
            return
        loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=2)


@dataclass
class _ToolRecord:
    name: str
    remote: str
    description: str
    input_schema: dict[str, Any]
    read_only: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "remote": self.remote,
            "description": self.description,
            "input_schema": self.input_schema,
            "read_only": self.read_only,
        }


@dataclass
class _Cache:
    at: float = 0.0
    tools: list[_ToolRecord] = field(default_factory=list)


class McpManager:
    def __init__(
        self,
        *,
        config_path: str | os.PathLike[str] | None = None,
        repo_root: str | os.PathLike[str] | None = None,
        roster: agents_mod.Roster | None = None,
        session_factory: Callable[[McpServer], contextlib.AbstractAsyncContextManager]
        | None = None,
        cache_ttl_s: float = 30.0,
        limit: int = 16_000,
    ) -> None:
        self.repo_root = Path(repo_root or agents_mod.REPO_ROOT).expanduser().resolve()
        self.config_path = (
            Path(config_path).expanduser()
            if config_path
            else self.repo_root / "config" / "mcp_servers.yaml"
        )
        self._roster = roster
        self._session_factory = session_factory or self._session
        self.cache_ttl_s = max(0.0, float(cache_ttl_s))
        self.limit = max(1000, int(limit))
        self._loop = _Loop()
        self._lock = threading.RLock()
        self._cache: dict[str, _Cache] = {}
        self._status: dict[str, dict[str, Any]] = {}
        self._stderr: dict[str, str] = {}
        self._servers: dict[str, McpServer] | None = None
        self._version = ""

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        self._loop.close()

    def reload(self) -> dict[str, Any]:
        with self._lock:
            self._servers = None
            self._cache.clear()
            self._status.clear()
        return self.list()

    # -- read --------------------------------------------------------------
    def list(self) -> dict[str, Any]:
        servers = self._load()
        rows = []
        for server in servers.values():
            status = self._status.get(server.id) or {}
            cached = self._cache.get(server.id)
            rows.append(
                {
                    "id": server.id,
                    "command": [self._sanitize(server, part) for part in server.command],
                    "url": server.url,
                    "bearer_env": server.bearer_env,
                    "cwd": str(server.cwd),
                    "env_names": list(server.env_names),
                    "agents": list(server.agents),
                    "read_only": sorted(server.read_only),
                    "enabled": server.enabled,
                    "status": status.get("status")
                    or ("disabled" if not server.enabled else "configured"),
                    "healthy": status.get("healthy"),
                    "detail": status.get("detail") or "",
                    "tools_cached": len(cached.tools) if cached else 0,
                    "tools_at": _now() if cached else "",
                }
            )
        return {"ok": True, "at": _now(), "version": self._version, "servers": rows}

    def health(self, server_id: str) -> dict[str, Any]:
        server = self._server(server_id)
        if not server.enabled:
            return self._health_row(
                server, False, "disabled", "disabled by the registry"
            )
        started = time.perf_counter()
        try:
            self._run(server, self._initialize, server.timeout_s)
        except McpError as exc:
            return self._health_row(
                server, False, "failed", self._detail(server, exc.message)
            )
        except Exception as exc:  # noqa: BLE001 - a broken server is a visible health failure
            return self._health_row(
                server,
                False,
                "failed",
                self._detail(server, f"{type(exc).__name__}: {exc}"),
            )
        return self._health_row(
            server, True, "ok", "", int((time.perf_counter() - started) * 1000)
        )

    def tools(
        self, server_id: str, *, refresh: bool = False, timeout_s: float | None = None
    ) -> dict[str, Any]:
        server = self._server(server_id)
        if timeout_s is not None:
            server = replace(server, timeout_s=timeout_s)
        if not server.enabled:
            raise McpError(409, "mcp_disabled", f"MCP server {server.id!r} is disabled")
        with self._lock:
            cached = self._cache.get(server.id)
            if (
                cached
                and not refresh
                and time.monotonic() - cached.at <= self.cache_ttl_s
            ):
                return {
                    "ok": True,
                    "at": _now(),
                    "server": server.id,
                    "tools": [row.as_dict() for row in cached.tools],
                    "cached": True,
                }
        try:
            result = self._run(server, self._list_tools, server.timeout_s)
        except McpError as exc:
            self._status[server.id] = {
                "status": "failed",
                "healthy": False,
                "detail": self._detail(server, exc.message),
                "at": _now(),
            }
            raise
        except Exception as exc:
            detail = self._detail(server, f"{type(exc).__name__}: {exc}")
            self._status[server.id] = {
                "status": "failed",
                "healthy": False,
                "detail": detail,
                "at": _now(),
            }
            raise McpError(502, "mcp_protocol_error", detail) from exc
        records = self._records(server, result)
        with self._lock:
            self._cache[server.id] = _Cache(time.monotonic(), records)
            self._status[server.id] = {
                "status": "ok",
                "healthy": True,
                "detail": "",
                "at": _now(),
            }
        return {
            "ok": True,
            "at": _now(),
            "server": server.id,
            "tools": [row.as_dict() for row in records],
            "cached": False,
        }

    def call(
        self,
        server_id: str,
        tool: str,
        arguments: dict[str, Any] | None = None,
        ctx: Any = None,
        *,
        agent: str = "",
        owner: bool = False,
    ) -> dict[str, Any]:
        if ctx is not None:
            agent = agent or str(getattr(ctx, "agent", "") or "")
            owner = owner or bool(getattr(ctx, "owner", False))
        server = self._server(server_id)
        if not server.enabled:
            raise McpError(409, "mcp_disabled", f"MCP server {server.id!r} is disabled")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise McpError(400, "invalid_arguments", "MCP arguments must be an object")
        records = self.tools(server.id)["tools"]
        record = self._resolve_tool(server, tool, records)
        if not self._permitted(server, record, agent=agent, owner=owner):
            raise McpError(
                403,
                "mcp_permission_denied",
                f"{record.name} is not permitted for this caller",
            )
        try:
            result = self._run(
                server,
                lambda session: session.call_tool(record.remote, arguments=arguments),
                server.tool_timeout_s,
            )
        except McpError as exc:
            self._status[server.id] = {
                "status": "failed",
                "healthy": False,
                "detail": self._detail(server, exc.message),
                "at": _now(),
            }
            raise
        except Exception as exc:
            detail = self._detail(server, f"{type(exc).__name__}: {exc}")
            self._status[server.id] = {
                "status": "failed",
                "healthy": False,
                "detail": detail,
                "at": _now(),
            }
            raise McpError(502, "mcp_call_failed", detail) from exc
        normalized = self._normalize(server, result)
        self._status[server.id] = {
            "status": "ok",
            "healthy": True,
            "detail": "" if normalized["ok"] else normalized["text"][:500],
            "at": _now(),
        }
        return {
            "ok": True,
            "at": _now(),
            "server": server.id,
            "tool": record.name,
            "success": normalized["ok"],
            "result": normalized,
        }

    def call_by_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        ctx: Any = None,
        *,
        agent: str = "",
        owner: bool = False,
    ) -> dict[str, Any]:
        """Resolve one canonical tool name (``server.tool`` or ``ops_health``)."""
        if ctx is not None:
            agent = agent or str(getattr(ctx, "agent", "") or "")
            owner = owner or bool(getattr(ctx, "owner", False))
        requested = _text(name)
        servers = list(self._load().values())
        matching = [
            server
            for server in servers
            if requested.startswith(server.prefix or f"{server.id}.")
        ]
        # A name nobody owns is never offered to the owner's connectors to try.
        for server in matching or [row for row in servers if not row.connector]:
            try:
                records = self.tools(server.id)["tools"]
            except McpError:
                continue
            try:
                record = self._resolve_tool(server, requested, records)
            except McpError:
                continue
            return self.call(
                server.id, record.name, arguments, agent=agent, owner=owner
            )
        raise McpError(
            404, "mcp_unknown_tool", f"unknown registered MCP tool {requested!r}"
        )

    def knows(self, name: str) -> bool:
        """Could `call_by_tool` find this name? No connector of the owner's is started to find out."""
        requested = _text(name)
        if not requested:
            return False
        servers = list(self._load().values())
        if any(requested.startswith(server.prefix or f"{server.id}.") for server in servers):
            return True
        for server in servers:
            if server.connector:
                continue
            try:
                records = self.tools(server.id)["tools"]
            except McpError:
                continue
            if any(requested in (record["name"], record["remote"]) for record in records):
                return True
        return False

    # -- internals ---------------------------------------------------------
    def _load(self) -> dict[str, McpServer]:
        servers = dict(self._load_registry())
        for row in connectors_mod.active():
            # One of Faraday's own names is never taken over.
            if row.id in servers:
                continue
            try:
                command, url = connectors_mod.launch(row)
            except connectors_mod.ConnectorError:
                continue
            servers[row.id] = McpServer(
                id=row.id,
                command=tuple(command),
                cwd=connectors_mod.install_dir(row.id),
                env_names=row.needs,
                url=url,
                bearer_env=row.needs[0] if url and row.needs else "",
                timeout_s=20.0,
                tool_timeout_s=60.0,
                connector=True,
            )
        return servers

    def _load_registry(self) -> dict[str, McpServer]:
        with self._lock:
            if self._servers is not None:
                return self._servers
        if yaml is None:
            raise McpError(
                500, "yaml_missing", "PyYAML is required to read the MCP registry"
            )
        try:
            raw = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise McpError(
                503,
                "mcp_registry_missing",
                f"MCP registry not found: {self.config_path}",
            ) from exc
        except (OSError, ValueError) as exc:
            raise McpError(
                400, "mcp_registry_invalid", f"cannot read {self.config_path}: {exc}"
            ) from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("servers"), dict):
            raise McpError(
                400,
                "mcp_registry_invalid",
                "mcp_servers.yaml must contain a servers mapping",
            )
        from .. import plugin_data
        for overlay_path in plugin_data.files(plugin_data.MCP_SERVERS):
            try:
                overlay = yaml.safe_load(overlay_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise McpError(
                    400,
                    "mcp_registry_invalid",
                    f"cannot read {overlay_path}: {exc}",
                ) from exc
            if isinstance(overlay, dict) and isinstance(overlay.get("servers"), dict):
                for server_id, patch in overlay["servers"].items():
                    if not isinstance(patch, dict):
                        continue
                    if server_id not in raw["servers"]:
                        # Plugin is adding a brand-new server
                        raw["servers"][server_id] = dict(patch)
                    else:
                        # Plugin is patching an existing server
                        spec = raw["servers"][server_id]
                        if isinstance(spec, dict):
                            for key, value in patch.items():
                                if key in {"read_only", "agents", "tools", "env_names"} and isinstance(value, list):
                                    current = spec.get(key) or []
                                    spec[key] = list(dict.fromkeys([*current, *value]))
                                else:
                                    spec[key] = value
        servers: dict[str, McpServer] = {}
        for server_id, spec in raw["servers"].items():
            if not re.fullmatch(
                r"[a-z][a-z0-9_-]{0,63}", str(server_id)
            ) or not isinstance(spec, dict):
                raise McpError(
                    400,
                    "mcp_registry_invalid",
                    f"invalid MCP server entry {server_id!r}",
                )
            url = str(spec.get("url") or "").strip()
            command = spec.get("command")
            if url:
                if not url.startswith(("http://", "https://")):
                    raise McpError(
                        400,
                        "mcp_registry_invalid",
                        f"{server_id}.url must be an http(s) URL",
                    )
                command = []
            elif (
                not isinstance(command, list)
                or not command
                or not all(isinstance(part, str) for part in command)
            ):
                raise McpError(
                    400,
                    "mcp_registry_invalid",
                    f"{server_id}.command must be a list of strings, or give a url",
                )
            command = [
                sys.executable if part == "{python}" else part for part in command
            ]
            cwd_raw = str(spec.get("cwd") or ".")
            cwd = Path(cwd_raw).expanduser()
            if not cwd.is_absolute():
                cwd = self.repo_root / cwd
            try:
                cwd = cwd.resolve(strict=True)
            except OSError as exc:
                raise McpError(
                    400,
                    "mcp_registry_invalid",
                    f"{server_id}.cwd is not available: {exc}",
                ) from exc
            if not cwd.is_dir() or not cwd.is_relative_to(self.repo_root):
                raise McpError(
                    400,
                    "mcp_registry_invalid",
                    f"{server_id}.cwd must be inside the repository",
                )
            env_names = spec.get("env_names") or []
            agents = spec.get("agents") or []
            read_only = spec.get("read_only") or []
            tools = spec.get("tools") or []
            for label, value in (
                ("env_names", env_names),
                ("agents", agents),
                ("read_only", read_only),
                ("tools", tools),
            ):
                if not isinstance(value, list) or not all(
                    isinstance(item, str) for item in value
                ):
                    raise McpError(
                        400,
                        "mcp_registry_invalid",
                        f"{server_id}.{label} must be a list of strings",
                    )
            env_map = spec.get("env")
            literal_keys: tuple[str, ...] = ()
            if isinstance(env_map, dict):
                literal_keys = tuple(
                    str(key)
                    for key, value in env_map.items()
                    if not re.fullmatch(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", str(value or ""))
                )
            servers[str(server_id)] = McpServer(
                id=str(server_id),
                command=tuple(command),
                cwd=cwd,
                env_names=tuple(env_names),
                agents=tuple(agents),
                read_only=frozenset(read_only),
                tools=frozenset(tools),
                enabled=spec.get("enabled", True) is not False,
                timeout_s=max(0.1, float(spec.get("timeout_s", 10))),
                tool_timeout_s=max(0.1, float(spec.get("tool_timeout_s", 30))),
                prefix=str(spec.get("prefix") or ""),
                url=url,
                bearer_env=str(spec.get("bearer_env") or "").strip(),
                share=spec.get("share", False) is True,
                env_literal_keys=literal_keys,
            )
        if not servers:
            raise McpError(
                400, "mcp_registry_invalid", "mcp_servers.yaml declares no servers"
            )
        with self._lock:
            self._servers = servers
            self._version = str(raw.get("version") or "unversioned")
        return servers

    def _server(self, server_id: str) -> McpServer:
        servers = self._load()
        server = servers.get(_text(server_id))
        if server is None:
            raise McpError(
                404, "mcp_unknown_server", f"unknown MCP server {server_id!r}"
            )
        return server

    def _health_row(
        self,
        server: McpServer,
        healthy: bool,
        status: str,
        detail: str,
        latency_ms: int = 0,
    ) -> dict[str, Any]:
        self._status[server.id] = {
            "status": status,
            "healthy": healthy,
            "detail": detail,
            "at": _now(),
        }
        return {
            "ok": True,
            "at": _now(),
            "server": server.id,
            "healthy": healthy,
            "status": status,
            "detail": detail,
            "latency_ms": latency_ms,
        }

    def _child_env(self, server: McpServer) -> dict[str, str]:
        keep = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TZ")
        env = {name: os.environ[name] for name in keep if name in os.environ}
        if not server.connector:
            env["PYTHONPATH"] = str(self.repo_root)
        env["PYTHONUNBUFFERED"] = "1"
        for name in server.env_names:
            if name in os.environ:
                env[name] = os.environ[name]
        return env

    def _session(self, server: McpServer):
        return self._session_async(server)

    @contextlib.asynccontextmanager
    async def _session_async(self, server: McpServer):
        if server.url:
            async with self._http_session(server) as session:
                yield session
            return
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=server.command[0],
            args=list(server.command[1:]),
            cwd=server.cwd,
            env=self._child_env(server),
        )
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as errlog:
            try:
                async with (
                    stdio_client(params, errlog=errlog) as (read, write),
                    ClientSession(
                        read, write, read_timeout_seconds=server.timeout_s
                    ) as session,
                ):
                    await session.initialize()
                    yield session
            finally:
                try:
                    errlog.seek(0)
                    self._stderr[server.id] = errlog.read()[-4000:]
                except (OSError, ValueError):
                    pass

    @contextlib.asynccontextmanager
    async def _http_session(self, server: McpServer):
        from mcp import ClientSession
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

        headers: dict[str, str] = {}
        token = os.environ.get(server.bearer_env, "").strip() if server.bearer_env else ""
        if token:
            headers["Authorization"] = f"Bearer {token}"
        async with (
            create_mcp_http_client(headers=headers) as http,
            streamable_http_client(server.url, http_client=http) as streams,
        ):
            read, write = streams[0], streams[1]
            async with ClientSession(read, write, read_timeout_seconds=server.timeout_s) as session:
                await session.initialize()
                yield session

    async def _initialize(self, _session) -> None:
        return None

    async def _list_tools(self, session):
        return await session.list_tools()

    def _run(self, server: McpServer, action: Callable[[Any], Any], timeout_s: float):
        async def execute():
            async with self._session_factory(server) as session:
                return await asyncio.wait_for(
                    action(session), timeout=max(0.1, timeout_s)
                )

        # Room to stop the program: giving up first would leave it running.
        return self._loop.run(execute(), timeout_s + 12.0)

    def _records(self, server: McpServer, result: Any) -> list[_ToolRecord]:
        records: list[_ToolRecord] = []
        for tool in getattr(result, "tools", None) or []:
            remote = _text(getattr(tool, "name", ""))
            if not remote:
                continue
            canonical = server.canonical(remote)
            base = canonical.rsplit(".", 1)[-1]
            allowed = (
                not server.tools
                or remote in server.tools
                or base in server.tools
                or canonical in server.tools
            )
            if not allowed:
                continue
            schema = (
                getattr(tool, "inputSchema", None)
                or getattr(tool, "input_schema", None)
                or {}
            )
            records.append(
                _ToolRecord(
                    name=canonical,
                    remote=remote,
                    description=_text(getattr(tool, "description", ""))[:2000],
                    input_schema=schema if isinstance(schema, dict) else {},
                    read_only=remote in server.read_only
                    or base in server.read_only
                    or canonical in server.read_only,
                )
            )
        records.sort(key=lambda record: record.name)
        return records

    def _resolve_tool(
        self, server: McpServer, requested: str, records: list[dict[str, Any]]
    ) -> _ToolRecord:
        wanted = _text(requested)
        for record in records:
            if wanted in (record["name"], record["remote"]):
                return _ToolRecord(
                    name=record["name"],
                    remote=record["remote"],
                    description=record["description"],
                    input_schema=record["input_schema"],
                    read_only=bool(record["read_only"]),
                )
        raise McpError(
            404,
            "mcp_unknown_tool",
            f"unknown tool {wanted!r} on MCP server {server.id!r}",
        )

    def _roster_value(self) -> agents_mod.Roster | None:
        if self._roster is not None:
            return self._roster
        try:
            self._roster = agents_mod.load_roster()
        except Exception:  # noqa: BLE001 - roster unavailable means agent permission fails closed
            return None
        return self._roster

    def _permitted(
        self, server: McpServer, record: _ToolRecord, *, agent: str, owner: bool
    ) -> bool:
        if owner:
            return bool(record.read_only)
        name = _text(agent)
        if server.connector:
            # The run's own approval, with the arguments shown, comes before this.
            return bool(name)
        if not name or (server.agents and name not in server.agents):
            return False
        roster = self._roster_value()
        if roster is None:
            return False
        spec = roster.agents.get(name)
        return not (
            spec is None
            or record.name in roster.owner_only
            or record.name not in spec.tools
        )

    def _sanitize(self, server: McpServer, text: str) -> str:
        clean = str(text or "")
        for name in server.env_names:
            value = os.environ.get(name, "")
            if value:
                clean = clean.replace(value, "<redacted>")
        return _bounded(clean, 2000)

    def _detail(self, server: McpServer, text: str) -> str:
        detail = self._sanitize(server, text)
        stderr = self._sanitize(server, self._stderr.get(server.id, "")).strip()
        if stderr:
            detail = f"{detail} · stderr: {stderr}"
        return _bounded(detail, 3000)

    def _redact_object(self, value: Any, server: McpServer) -> Any:
        if isinstance(value, str):
            return self._sanitize(server, value)
        if isinstance(value, list):
            return [self._redact_object(item, server) for item in value]
        if isinstance(value, dict):
            return {
                str(key): self._redact_object(item, server)
                for key, item in value.items()
            }
        return value

    def _normalize(self, server: McpServer, result: Any) -> dict[str, Any]:
        parts: list[str] = []
        content = getattr(result, "content", None)
        if isinstance(content, list):
            for item in content:
                text = getattr(item, "text", None)
                if text is not None:
                    parts.append(str(text))
                elif isinstance(item, dict) and "text" in item:
                    parts.append(str(item["text"]))
        structured = getattr(result, "structuredContent", None)
        if structured is None:
            structured = getattr(result, "structured_content", None)
        text = "\n".join(parts)
        if not text and structured is not None:
            with contextlib.suppress(TypeError, ValueError):
                text = json.dumps(structured, sort_keys=True)
        text = _bounded(self._sanitize(server, text), self.limit)
        is_error = bool(
            getattr(result, "isError", False) or getattr(result, "is_error", False)
        )
        return {
            "ok": not is_error,
            "text": text,
            "structured": self._redact_object(structured, server)
            if structured is None
            or isinstance(structured, (dict, list, str, int, float, bool))
            else self._sanitize(server, str(structured)),
            "is_error": is_error,
        }

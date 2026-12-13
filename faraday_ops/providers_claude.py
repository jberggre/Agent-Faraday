"""Claude Code structured CLI adapter, profile isolation, and permission bridge."""
from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import childenv
from .providers_conformance import (
    MAX_TEXT_CHARS,
    STDERR_TAIL,
    STREAM_EOF,
    AgentProtocol,
    AuthStatus,
    CapabilityManifest,
    EventCollector,
    NormalizedEvent,
    ProviderRunResult,
    StreamTail,
    drain_stream,
    evaluate_approval,
    read_ndjson_lines,
    redact_sensitive,
    safe_close_stream,
)
from .workbench.procs import stop_process_group

CLAUDE_PROFILES: tuple[str, ...] = (
    "claude_subscription_controlled",
    "claude_api_isolated",
)
PROFILE_SUBSCRIPTION = "claude_subscription_controlled"
PROFILE_API_ISOLATED = "claude_api_isolated"

DEFAULT_CREDENTIALS_PATH = Path.home() / ".claude" / ".credentials.json"
OAUTH_ENV_VARS: tuple[str, ...] = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_OAUTH_TOKEN")
API_KEY_ENV_VAR = "ANTHROPIC_API_KEY"
FORBIDDEN_FLAGS: frozenset[str] = frozenset({"--dangerously-skip-permissions"})


class ClaudeAdapterError(RuntimeError):
    """Raised on invalid Claude profile, credential fallback, or launch failure."""


def permission_prompt_mcp_config(
    python_exe: str | Path,
    server_script: str | Path,
    *,
    server_name: str = "faraday_permissions",
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Build a strict MCP config mapping pointing Claude to Faraday's permission server."""
    exe = str(python_exe).strip()
    script = str(server_script).strip()
    if not exe:
        raise ClaudeAdapterError("python_exe must be non-empty")
    if not script:
        raise ClaudeAdapterError("server_script must be non-empty")
    name = str(server_name or "faraday_permissions").strip()
    if not name:
        raise ClaudeAdapterError("server_name must be non-empty")
    return {
        "mcpServers": {
            name: {
                "command": exe,
                "args": [script],
                "env": {str(k): str(v) for k, v in (env or {}).items()},
            }
        }
    }


def permission_prompt_tool_name(
    server_name: str = "faraday_permissions",
    tool_name: str = "permission_prompt",
) -> str:
    """Return the MCP tool identifier Claude CLI expects for ``--permission-prompt-tool``."""
    return f"mcp__{server_name}__{tool_name}"


def _validate_profile(profile: str) -> str:
    cleaned = str(profile or "").strip()
    if cleaned not in CLAUDE_PROFILES:
        known = ", ".join(CLAUDE_PROFILES)
        raise ClaudeAdapterError(f"invalid Claude profile {profile!r} (expected one of: {known})")
    return cleaned


def _validate_command(command: Sequence[str], extra_args: Sequence[str] = ()) -> list[str]:
    parts = [str(part) for part in command if str(part)]
    if not parts:
        raise ClaudeAdapterError("no Claude command was given")
    for token in (*parts, *(str(arg) for arg in extra_args)):
        if token in FORBIDDEN_FLAGS or token.startswith("--dangerously-skip-permissions="):
            raise ClaudeAdapterError("refusing --dangerously-skip-permissions")
    found = shutil.which(parts[0]) or parts[0]
    if any("freebuff" in path.casefold() for path in (parts[0], found, os.path.realpath(found))):
        raise ClaudeAdapterError("freebuff is never used")
    return parts


def _read_subscription_token(credentials_path: Path) -> str:
    try:
        payload = json.loads(credentials_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    oauth = payload.get("claudeAiOauth")
    if isinstance(oauth, dict):
        for key in ("accessToken", "access_token"):
            val = str(oauth.get(key) or "").strip()
            if val:
                return val
    for key in ("accessToken", "access_token"):
        val = str(payload.get(key) or "").strip()
        if val:
            return val
    return ""


def _resolve_oauth_token(
    *,
    oauth_token: str | None,
    env: Mapping[str, str] | None,
    credentials_path: Path,
) -> tuple[str, str]:
    if oauth_token and oauth_token.strip():
        return oauth_token.strip(), "explicit oauth_token"
    for source_name, source in (("explicit env", env or {}), ("environment", os.environ)):
        for var in OAUTH_ENV_VARS:
            val = str(source.get(var) or "").strip()
            if val:
                return val, f"{source_name} ({var})"
    file_token = _read_subscription_token(credentials_path)
    if file_token:
        return file_token, f"credentials file ({credentials_path})"
    return "", ""


def _resolve_api_key(
    *,
    api_key: str | None,
    env: Mapping[str, str] | None,
) -> tuple[str, str]:
    if api_key and api_key.strip():
        return api_key.strip(), "explicit api_key"
    if env and str(env.get(API_KEY_ENV_VAR) or "").strip():
        return str(env[API_KEY_ENV_VAR]).strip(), f"explicit env ({API_KEY_ENV_VAR})"
    ambient = str(os.environ.get(API_KEY_ENV_VAR) or "").strip()
    if ambient:
        return ambient, f"environment ({API_KEY_ENV_VAR})"
    return "", ""


def _normalize_usage(raw_usage: Any) -> dict[str, int]:
    if not isinstance(raw_usage, dict):
        return {}
    mapping = {
        "input_tokens": "prompt",
        "prompt_tokens": "prompt",
        "output_tokens": "completion",
        "completion_tokens": "completion",
        "cache_read_input_tokens": "cached",
        "cache_creation_input_tokens": "cache_write",
    }
    usage: dict[str, int] = {}
    for src_key, dst_key in mapping.items():
        val = raw_usage.get(src_key)
        if isinstance(val, int) and not isinstance(val, bool):
            usage[dst_key] = usage.get(dst_key, 0) + val
    if "prompt" in usage or "completion" in usage:
        usage.setdefault("total", usage.get("prompt", 0) + usage.get("completion", 0))
    return usage


def _looks_like_missing_session(text: str) -> bool:
    lowered = text.casefold()
    return any(
        needle in lowered
        for needle in (
            "no conversation found",
            "session not found",
            "unknown session",
            "missing session",
            "could not resume",
        )
    )


@dataclass(frozen=True)
class ClaudeAgentSpec:
    """Declarative specification for a Claude Code adapter instance."""

    name: str = "claude-code"
    profile: str = PROFILE_SUBSCRIPTION
    model: str = ""
    max_turns: int = 8
    allowed_tools: tuple[str, ...] = ("Read", "Glob", "Grep")
    disallowed_tools: tuple[str, ...] = ()
    permission_prompt_tool: str = ""
    system_prompt: str = ""
    timeout_s: float = 300.0
    command: tuple[str, ...] = ("claude",)
    require_credentials: bool = False

    def __post_init__(self) -> None:
        _validate_profile(self.profile)
        if self.max_turns < 1:
            raise ClaudeAdapterError("max_turns must be at least 1")
        _validate_command(self.command)

    def to_adapter(self, **overrides: Any) -> ClaudeCodeAdapter:
        """Build a configured ``ClaudeCodeAdapter`` from this spec."""
        params: dict[str, Any] = {
            "profile": self.profile,
            "command": self.command,
            "model": self.model or None,
            "max_turns": self.max_turns,
            "allowed_tools": self.allowed_tools,
            "disallowed_tools": self.disallowed_tools,
            "permission_prompt_tool": self.permission_prompt_tool or None,
            "system_prompt": self.system_prompt or None,
            "timeout_s": self.timeout_s,
            "require_credentials": self.require_credentials,
        }
        params.update(overrides)
        return ClaudeCodeAdapter(**params)

    def probe(self) -> CapabilityManifest:
        return self.to_adapter().probe()

    def auth_status(self) -> AuthStatus:
        return self.to_adapter().auth_status()

    def start_and_run(
        self,
        prompt: str,
        cwd: Path | str,
        *,
        session_id: str | None = None,
        timeout_s: float | None = None,
        cancel: threading.Event | None = None,
        on_event: Callable[[NormalizedEvent], None] | None = None,
        approval_fn: Callable[[dict[str, Any]], Any] | None = None,
        **kwargs: Any,
    ) -> ProviderRunResult:
        return self.to_adapter().start_and_run(
            prompt,
            cwd,
            session_id=session_id,
            timeout_s=self.timeout_s if timeout_s is None else timeout_s,
            cancel=cancel,
            on_event=on_event,
            approval_fn=approval_fn,
            **kwargs,
        )


class ClaudeCodeAdapter:
    """Structured Claude Code CLI adapter with strict profile isolation and approval bridge."""

    def __init__(
        self,
        *,
        profile: str = PROFILE_SUBSCRIPTION,
        command: Sequence[str] = ("claude",),
        model: str | None = None,
        max_turns: int = 8,
        allowed_tools: Sequence[str] = ("Read", "Glob", "Grep"),
        disallowed_tools: Sequence[str] = (),
        mcp_config: dict[str, Any] | Path | str | None = None,
        permission_prompt_tool: str | None = None,
        system_prompt: str | None = None,
        timeout_s: float = 300.0,
        env: Mapping[str, str] | None = None,
        api_key: str | None = None,
        oauth_token: str | None = None,
        credentials_path: Path | str | None = None,
        require_credentials: bool = False,
        extra_args: Sequence[str] = (),
    ) -> None:
        self.profile = _validate_profile(profile)
        self.extra_args = tuple(str(a) for a in extra_args)
        self.command = tuple(_validate_command(command, self.extra_args))
        self.model = str(model or "").strip()
        if max_turns < 1:
            raise ClaudeAdapterError("max_turns must be at least 1")
        self.max_turns = int(max_turns)
        self.allowed_tools = tuple(str(t) for t in allowed_tools if str(t).strip())
        self.disallowed_tools = tuple(str(t) for t in disallowed_tools if str(t).strip())
        self.mcp_config = mcp_config
        self.permission_prompt_tool = str(permission_prompt_tool or "").strip()
        self.system_prompt = str(system_prompt or "").strip()
        self.timeout_s = max(0.05, float(timeout_s))
        self.env = dict(env or {})
        self.api_key = api_key
        self.oauth_token = oauth_token
        self._explicit_credentials_path = credentials_path is not None
        self.credentials_path = (
            Path(credentials_path).expanduser() if credentials_path is not None else DEFAULT_CREDENTIALS_PATH
        )
        self.require_credentials = bool(require_credentials)
        self._validate_credential_isolation(strict_missing=False)

    @staticmethod
    def permission_prompt_mcp_config(
        python_exe: str | Path,
        server_script: str | Path,
        *,
        server_name: str = "faraday_permissions",
        env: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Build a strict MCP config mapping pointing Claude to Faraday's permission server."""
        return permission_prompt_mcp_config(python_exe, server_script, server_name=server_name, env=env)

    def _validate_credential_isolation(self, *, strict_missing: bool) -> tuple[str, list[str]]:
        """Enforce strict profile separation and refuse silent credential fallback."""
        secrets_to_redact: list[str] = []
        if self.profile == PROFILE_SUBSCRIPTION:
            if self.api_key and self.api_key.strip():
                raise ClaudeAdapterError(
                    "silent credential fallback blocked: claude_subscription_controlled cannot use api_key"
                )
            if str(self.env.get(API_KEY_ENV_VAR) or "").strip():
                raise ClaudeAdapterError(
                    "silent credential fallback blocked: claude_subscription_controlled refuses ANTHROPIC_API_KEY"
                )
            token, _source = _resolve_oauth_token(
                oauth_token=self.oauth_token,
                env=self.env,
                credentials_path=self.credentials_path,
            )
            if token:
                secrets_to_redact.append(token)
            ambient_api = str(os.environ.get(API_KEY_ENV_VAR) or "").strip()
            if ambient_api:
                secrets_to_redact.append(ambient_api)
            if strict_missing and (self.require_credentials or self._explicit_credentials_path) and not token:
                if ambient_api:
                    raise ClaudeAdapterError(
                        "silent credential fallback blocked: subscription credentials missing "
                        "and ANTHROPIC_API_KEY fallback is disabled"
                    )
                raise ClaudeAdapterError("claude_subscription_controlled has no subscription credentials")
            return token, secrets_to_redact

        if self.oauth_token and self.oauth_token.strip():
            raise ClaudeAdapterError(
                "silent credential fallback blocked: claude_api_isolated cannot use oauth_token"
            )
        for var in OAUTH_ENV_VARS:
            if str(self.env.get(var) or "").strip():
                raise ClaudeAdapterError(
                    f"silent credential fallback blocked: claude_api_isolated refuses {var}"
                )
        key, _source = _resolve_api_key(api_key=self.api_key, env=self.env)
        if key:
            secrets_to_redact.append(key)
        if strict_missing and not key:
            raise ClaudeAdapterError(
                "silent credential fallback blocked: claude_api_isolated requires ANTHROPIC_API_KEY"
            )
        return key, secrets_to_redact

    def _build_child_env(self, isolated_dir: Path | None) -> tuple[dict[str, str], list[str]]:
        credential, secrets = self._validate_credential_isolation(strict_missing=True)
        merged = {**os.environ, **self.env}
        child_env = childenv.scrubbed(merged)
        child_env.pop(API_KEY_ENV_VAR, None)
        for var in OAUTH_ENV_VARS:
            child_env.pop(var, None)
        for key, value in self.env.items():
            if key != API_KEY_ENV_VAR and key not in OAUTH_ENV_VARS:
                child_env[key] = value

        if self.profile == PROFILE_SUBSCRIPTION:
            if self.oauth_token and self.oauth_token.strip():
                child_env["CLAUDE_CODE_OAUTH_TOKEN"] = self.oauth_token.strip()
            else:
                for var in OAUTH_ENV_VARS:
                    val = str(self.env.get(var) or os.environ.get(var) or "").strip()
                    if val:
                        child_env[var] = val
            if self._explicit_credentials_path and isolated_dir is not None:
                if self.credentials_path.is_file():
                    shutil.copy2(self.credentials_path, isolated_dir / ".credentials.json")
                child_env["CLAUDE_CONFIG_DIR"] = str(isolated_dir)
        else:
            child_env[API_KEY_ENV_VAR] = credential
            if isolated_dir is not None:
                child_env["CLAUDE_CONFIG_DIR"] = str(isolated_dir)
        return child_env, secrets

    def probe(self) -> CapabilityManifest:
        """Report capabilities for the configured Claude Code profile."""
        return CapabilityManifest(
            provider="claude_code",
            display_name="Claude Code",
            streaming=True,
            resume=True,
            approvals=True,
            cancellation=True,
            usage_reporting=True,
            tool_calls=True,
            structured_output=True,
            profiles=CLAUDE_PROFILES,
            transport="stream-json",
            extra={
                "active_profile": self.profile,
                "strict_mcp_config": True,
                "skip_permissions_allowed": False,
            },
        )

    def auth_status(self) -> AuthStatus:
        """Inspect credential availability for the selected Claude profile without secret leakage."""
        if self.profile == PROFILE_SUBSCRIPTION:
            token, source = _resolve_oauth_token(
                oauth_token=self.oauth_token,
                env=self.env,
                credentials_path=self.credentials_path,
            )
            if token:
                return AuthStatus(
                    authenticated=True,
                    profile=self.profile,
                    method="subscription",
                    detail=f"subscription credentials present via {source}",
                )
            ambient_api = str(os.environ.get(API_KEY_ENV_VAR) or "").strip()
            detail = "no Claude subscription credentials found"
            if ambient_api:
                detail += " (API key present in env but ignored to prevent silent fallback)"
            return AuthStatus(authenticated=False, profile=self.profile, method="subscription", detail=detail)

        key, source = _resolve_api_key(api_key=self.api_key, env=self.env)
        if key:
            return AuthStatus(
                authenticated=True,
                profile=self.profile,
                method="api_key",
                detail=f"isolated API key configured via {source}",
            )
        return AuthStatus(
            authenticated=False,
            profile=self.profile,
            method="api_key",
            detail="ANTHROPIC_API_KEY is missing (subscription fallback disabled)",
        )

    def build_argv(
        self,
        prompt: str,
        *,
        session_id: str | None = None,
        max_turns: int | None = None,
        allowed_tools: Sequence[str] | None = None,
        mcp_config_path: Path | None = None,
    ) -> list[str]:
        """Build a hardened non-interactive ``claude -p`` command vector."""
        turns = self.max_turns if max_turns is None else int(max_turns)
        if turns < 1:
            raise ClaudeAdapterError("max_turns must be at least 1")
        tools = tuple(
            str(t) for t in (self.allowed_tools if allowed_tools is None else allowed_tools) if str(t).strip()
        )
        argv = [*self.command, "-p", "--output-format", "stream-json", "--strict-mcp-config", "--max-turns", str(turns)]
        if tools:
            argv.extend(["--allowedTools", ",".join(tools)])
        if self.disallowed_tools:
            argv.extend(["--disallowedTools", ",".join(self.disallowed_tools)])
        if self.model:
            argv.extend(["--model", self.model])
        if self.system_prompt:
            argv.extend(["--append-system-prompt", self.system_prompt])
        if mcp_config_path is not None:
            argv.extend(["--mcp-config", str(mcp_config_path)])
        if self.permission_prompt_tool:
            argv.extend(["--permission-prompt-tool", self.permission_prompt_tool])
        req_session = str(session_id or "").strip()
        if req_session:
            argv.extend(["--resume", req_session])
        if self.extra_args:
            argv.extend(self.extra_args)
        for token in argv:
            if token in FORBIDDEN_FLAGS or token.startswith("--dangerously-skip-permissions="):
                raise ClaudeAdapterError("refusing --dangerously-skip-permissions")
        argv.append(prompt)
        return argv

    def start_and_run(
        self,
        prompt: str,
        cwd: Path | str,
        *,
        session_id: str | None = None,
        timeout_s: float | None = None,
        cancel: threading.Event | None = None,
        on_event: Callable[[NormalizedEvent], None] | None = None,
        approval_fn: Callable[[dict[str, Any]], Any] | None = None,
        max_turns: int | None = None,
        allowed_tools: Sequence[str] | None = None,
        **kwargs: Any,
    ) -> ProviderRunResult:
        """Run one Claude Code turn over structured NDJSON stdio and normalize all events."""
        del kwargs
        work_dir = Path(cwd).resolve()
        if not work_dir.is_dir():
            raise ClaudeAdapterError(f"cwd {work_dir} is not a directory")
        effective_timeout = self.timeout_s if timeout_s is None else max(0.05, float(timeout_s))
        run_id = f"claude-{uuid.uuid4().hex[:12]}"
        requested_session = str(session_id or "").strip()

        temp_dir = Path(tempfile.mkdtemp(prefix="faraday-claude-"))
        mcp_path: Path | None = None
        if isinstance(self.mcp_config, dict):
            mcp_path = temp_dir / "mcp_config.json"
            mcp_path.write_text(json.dumps(self.mcp_config, indent=2), encoding="utf-8")
        elif isinstance(self.mcp_config, (Path, str)) and str(self.mcp_config).strip():
            mcp_path = Path(self.mcp_config)

        try:
            isolated_dir = temp_dir / "claude_config"
            isolated_dir.mkdir(parents=True, exist_ok=True)
            child_env, secrets = self._build_child_env(isolated_dir)
            argv = self.build_argv(
                prompt,
                session_id=requested_session or None,
                max_turns=max_turns,
                allowed_tools=allowed_tools,
                mcp_config_path=mcp_path,
            )

            collector = EventCollector(run_id, secrets, on_event)
            collector.session_id = requested_session
            chunks: list[str] = []
            total_chars = 0
            tools_seen: list[str] = []
            refused: list[str] = []
            sources: list[dict[str, Any]] = []
            usage: dict[str, int] = {}
            final_error = ""
            stop_reason = ""
            timed_out = False
            cancelled = False
            terminal_emitted = False

            if cancel is not None and cancel.is_set():
                collector.emit("run.cancelled", error="cancelled before launch")
                return ProviderRunResult(
                    ok=False,
                    provider="claude_code",
                    profile=self.profile,
                    run_id=run_id,
                    session_id=collector.session_id,
                    stop_reason="cancelled",
                    events=tuple(collector.events),
                    error="cancelled before launch",
                    cancelled=True,
                )

            try:
                process = subprocess.Popen(
                    argv,
                    cwd=str(work_dir),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=child_env,
                    start_new_session=True,
                    close_fds=True,
                )
            except FileNotFoundError as exc:
                raise ClaudeAdapterError(f"{self.command[0]} is not installed") from exc
            except (OSError, ValueError) as exc:
                raise ClaudeAdapterError(f"{self.command[0]} could not start: {exc}") from exc

            lines: queue.Queue[Any] = queue.Queue()
            tail = StreamTail(STDERR_TAIL)
            reader = threading.Thread(
                target=read_ndjson_lines,
                args=(process.stdout, lines),
                kwargs={"error_factory": ClaudeAdapterError},
                name="claude-stdout",
                daemon=True,
            )
            drainer = threading.Thread(target=drain_stream, args=(process.stderr, tail), name="claude-stderr", daemon=True)
            reader.start()
            drainer.start()

            deadline = time.monotonic() + effective_timeout
            done = threading.Event()

            def watch() -> None:
                nonlocal timed_out, cancelled
                while not done.wait(0.02):
                    if cancel is not None and cancel.is_set():
                        cancelled = True
                        with contextlib.suppress(OSError, ValueError):
                            stop_process_group(process)
                        return
                    if time.monotonic() >= deadline:
                        timed_out = True
                        with contextlib.suppress(OSError, ValueError):
                            stop_process_group(process)
                        return

            watcher = threading.Thread(target=watch, name="claude-watch", daemon=True)
            watcher.start()

            def send_stdin(payload: dict[str, Any]) -> None:
                if process.stdin is None:
                    return
                with contextlib.suppress(OSError, ValueError):
                    process.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
                    process.stdin.flush()

            def handle_permission(packet: dict[str, Any]) -> None:
                raw_type = str(packet.get("type") or "permission_request")
                req = packet.get("request") if isinstance(packet.get("request"), dict) else packet
                req_id = str(packet.get("request_id") or req.get("request_id") or f"perm-{collector.seq + 1}")
                tool_name = str(req.get("tool_name") or req.get("tool") or req.get("name") or "tool")
                raw_input = req.get("input") if isinstance(req.get("input"), dict) else req.get("tool_input")
                tool_input = dict(raw_input) if isinstance(raw_input, dict) else {}

                allowed, digest, decision_reason, _proposed = evaluate_approval(
                    approval_fn,
                    provider="claude_code",
                    tool_name=tool_name,
                    tool_input=tool_input,
                    approval_id=req_id,
                    cwd=req.get("cwd") or work_dir,
                    action_kind=str(req.get("action_kind") or "tool_use"),
                    recipients=req.get("recipients") or (),
                    content=str(req.get("content") or ""),
                    summary=str(req.get("summary") or tool_name),
                    command=str(req.get("command") or tool_input.get("command") or ""),
                    destination=str(req.get("destination") or ""),
                )
                collector.emit(
                    "approval.requested",
                    tool_name=tool_name,
                    tool_input=tool_input,
                    approval_id=req_id,
                    action_digest=digest,
                    raw_type=raw_type,
                )
                if not allowed and tool_name:
                    refused.append(tool_name)
                decision = "allow" if allowed else "deny"
                collector.emit(
                    "approval.decided",
                    tool_name=tool_name,
                    approval_id=req_id,
                    action_digest=digest,
                    decision=decision,
                    data={"reason": decision_reason},
                    raw_type=raw_type,
                )
                if raw_type == "control_request":
                    send_stdin(
                        {
                            "type": "control_response",
                            "response": {
                                "subtype": "success",
                                "request_id": req_id,
                                "response": {"behavior": "allow" if allowed else "deny", "message": decision_reason},
                            },
                        }
                    )
                else:
                    send_stdin(
                        {
                            "type": "permission_response",
                            "request_id": req_id,
                            "allowed": allowed,
                            "decision": decision,
                            "action_digest": digest,
                        }
                    )

            def append_text(delta: str, raw_type: str) -> None:
                nonlocal total_chars
                if not delta:
                    return
                total_chars += len(delta)
                if total_chars > MAX_TEXT_CHARS:
                    raise ClaudeAdapterError(f"Claude output exceeded {MAX_TEXT_CHARS} characters")
                safe_delta = redact_sensitive(delta, secrets)
                chunks.append(safe_delta)
                collector.emit("message.delta", text=safe_delta, raw_type=raw_type)

            try:
                started_emitted = False
                while True:
                    if cancel is not None and cancel.is_set():
                        cancelled = True
                        with contextlib.suppress(OSError, ValueError):
                            stop_process_group(process)
                        break
                    if time.monotonic() >= deadline:
                        timed_out = True
                        with contextlib.suppress(OSError, ValueError):
                            stop_process_group(process)
                        break
                    try:
                        item = lines.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    if item is STREAM_EOF:
                        break
                    if isinstance(item, ClaudeAdapterError):
                        final_error = str(item)
                        break
                    try:
                        packet = json.loads(item)
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(packet, dict):
                        continue

                    ptype = str(packet.get("type") or "")
                    if packet.get("session_id"):
                        collector.session_id = str(packet["session_id"])

                    if ptype == "system":
                        if not started_emitted:
                            started_emitted = True
                            collector.emit("run.started", raw_type=ptype)
                    elif ptype == "assistant":
                        if not started_emitted:
                            started_emitted = True
                            collector.emit("run.started", raw_type=ptype)
                        msg = packet.get("message") if isinstance(packet.get("message"), dict) else {}
                        for block in msg.get("content") or []:
                            if not isinstance(block, dict):
                                continue
                            btype = str(block.get("type") or "")
                            if btype == "text":
                                append_text(str(block.get("text") or ""), ptype)
                            elif btype == "tool_use":
                                tname = str(block.get("name") or "")
                                tinput = block.get("input") if isinstance(block.get("input"), dict) else {}
                                if tname and tname not in tools_seen:
                                    tools_seen.append(tname)
                                collector.emit(
                                    "tool.requested",
                                    tool_name=tname,
                                    tool_call_id=str(block.get("id") or ""),
                                    tool_input=tinput,
                                    raw_type=ptype,
                                )
                        msg_usage = _normalize_usage(msg.get("usage") or packet.get("usage"))
                        if msg_usage:
                            usage.update(msg_usage)
                            collector.emit("usage.updated", usage=dict(usage), raw_type=ptype)
                    elif ptype in ("stream_event", "content_block_delta"):
                        if not started_emitted:
                            started_emitted = True
                            collector.emit("run.started", raw_type=ptype)
                        ev_body = packet.get("event") if isinstance(packet.get("event"), dict) else packet
                        delta = ev_body.get("delta") if isinstance(ev_body.get("delta"), dict) else {}
                        if str(delta.get("type") or "") == "text_delta" or "text" in delta:
                            append_text(str(delta.get("text") or ""), ptype)
                    elif ptype in ("permission_request", "control_request"):
                        if not started_emitted:
                            started_emitted = True
                            collector.emit("run.started", raw_type=ptype)
                        handle_permission(packet)
                    elif ptype in ("source", "attribution"):
                        src_list = packet.get("sources")
                        if isinstance(src_list, list):
                            cleaned_sources = tuple(dict(s) for s in src_list if isinstance(s, dict))
                        else:
                            cleaned_sources = (
                                {
                                    "source_uri": str(packet.get("source_uri") or ""),
                                    "display_name": str(packet.get("display_name") or ""),
                                    "source_system": str(packet.get("source_system") or "claude_code"),
                                },
                            )
                        sources.extend(cleaned_sources)
                        collector.emit("source.attributed", sources=cleaned_sources, raw_type=ptype)
                    elif ptype == "result":
                        if not started_emitted:
                            started_emitted = True
                            collector.emit("run.started", raw_type=ptype)
                        res_usage = _normalize_usage(packet.get("usage"))
                        if res_usage:
                            usage.update(res_usage)
                            collector.emit("usage.updated", usage=dict(usage), raw_type=ptype)
                        is_error = bool(packet.get("is_error")) or str(packet.get("subtype") or "").startswith("error")
                        result_text = str(packet.get("result") or "")
                        if is_error:
                            final_error = redact_sensitive(
                                result_text or str(packet.get("error") or packet.get("subtype") or "claude failed"),
                                secrets,
                            )
                            stop_reason = "missing_session" if _looks_like_missing_session(final_error) else "error"
                            collector.emit("run.failed", error=final_error, raw_type=ptype)
                            terminal_emitted = True
                        else:
                            if result_text and not chunks:
                                append_text(result_text, ptype)
                            full_text = "".join(chunks)
                            if full_text:
                                collector.emit("message.completed", text=full_text, raw_type=ptype)
                            stop_reason = str(packet.get("subtype") or "end_turn")
                            if stop_reason == "success":
                                stop_reason = "end_turn"
                            collector.emit("run.completed", text=full_text, raw_type=ptype)
                            terminal_emitted = True
            finally:
                done.set()
                watcher.join(timeout=2.0)
                with contextlib.suppress(OSError, ValueError):
                    stop_process_group(process)
                reader.join(timeout=2.0)
                drainer.join(timeout=2.0)
                safe_close_stream(process.stdin)
                safe_close_stream(process.stdout)
                safe_close_stream(process.stderr)

            exit_code = process.poll()
            stderr_text = redact_sensitive(tail.text(), secrets)

            if cancelled:
                if not terminal_emitted:
                    collector.emit("run.cancelled", error="cancelled")
                return ProviderRunResult(
                    ok=False,
                    provider="claude_code",
                    profile=self.profile,
                    run_id=run_id,
                    session_id=collector.session_id,
                    text="".join(chunks),
                    stop_reason="cancelled",
                    events=tuple(collector.events),
                    tools=tuple(tools_seen),
                    refused=tuple(refused),
                    usage=usage,
                    sources=tuple(sources),
                    error="cancelled",
                    exit_code=exit_code,
                    cancelled=True,
                )

            if timed_out:
                err_msg = f"timed out after {effective_timeout:.2f}s"
                if not terminal_emitted:
                    collector.emit("run.failed", error=err_msg)
                return ProviderRunResult(
                    ok=False,
                    provider="claude_code",
                    profile=self.profile,
                    run_id=run_id,
                    session_id=collector.session_id,
                    text="".join(chunks),
                    stop_reason="timeout",
                    events=tuple(collector.events),
                    tools=tuple(tools_seen),
                    refused=tuple(refused),
                    usage=usage,
                    sources=tuple(sources),
                    error=err_msg,
                    exit_code=exit_code,
                    timed_out=True,
                )

            if final_error or exit_code not in (0, None) or not terminal_emitted:
                combined_err = final_error or stderr_text or f"claude exited with code {exit_code}"
                reason = stop_reason or ("missing_session" if _looks_like_missing_session(combined_err) else "error")
                if not terminal_emitted:
                    collector.emit("run.failed", error=combined_err)
                return ProviderRunResult(
                    ok=False,
                    provider="claude_code",
                    profile=self.profile,
                    run_id=run_id,
                    session_id=collector.session_id,
                    text="".join(chunks),
                    stop_reason=reason,
                    events=tuple(collector.events),
                    tools=tuple(tools_seen),
                    refused=tuple(refused),
                    usage=usage,
                    sources=tuple(sources),
                    error=combined_err,
                    exit_code=exit_code,
                )

            return ProviderRunResult(
                ok=True,
                provider="claude_code",
                profile=self.profile,
                run_id=run_id,
                session_id=collector.session_id,
                text="".join(chunks),
                stop_reason=stop_reason or "end_turn",
                events=tuple(collector.events),
                tools=tuple(tools_seen),
                refused=tuple(refused),
                usage=usage,
                sources=tuple(sources),
                exit_code=exit_code,
            )
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)


__all__ = [
    "AgentProtocol",
    "CLAUDE_PROFILES",
    "ClaudeAdapterError",
    "ClaudeAgentSpec",
    "ClaudeCodeAdapter",
    "PROFILE_API_ISOLATED",
    "PROFILE_SUBSCRIPTION",
    "permission_prompt_mcp_config",
    "permission_prompt_tool_name",
]

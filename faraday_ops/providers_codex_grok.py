"""Codex App Server JSON-RPC stdio adapter and opt-in stateless xAI Grok client."""
from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import childenv
from .providers_conformance import (
    MAX_TEXT_CHARS,
    STDERR_TAIL,
    STREAM_EOF,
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

DEFAULT_CODEX_COMMAND: tuple[str, ...] = ("codex", "app-server")
DEFAULT_CODEX_AUTH_FILE = Path.home() / ".codex" / "auth.json"
CODEX_ENV_VARS: tuple[str, ...] = ("OPENAI_API_KEY", "CODEX_ACCESS_TOKEN", "CHATGPT_ACCESS_TOKEN")

DEFAULT_XAI_BASE_URL = "https://api.x.ai/v1"
DEFAULT_GROK_MODEL = "grok-3"
DEFAULT_XAI_KEY_ENV = "XAI_API_KEY"


class CodexAdapterError(RuntimeError):
    """Raised on invalid Codex App Server configuration or launch failure."""


class GrokProviderError(RuntimeError):
    """Raised when xAI Grok is disabled, misconfigured, or a request fails."""


def _validate_codex_command(command: Sequence[str]) -> tuple[str, ...]:
    parts = tuple(str(part) for part in command if str(part))
    if not parts:
        raise CodexAdapterError("no Codex app-server command was given")
    for token in parts:
        lowered = token.strip().casefold()
        if lowered in ("mcp", "mcp-server") or "mcp-server" in lowered:
            raise CodexAdapterError(
                "removed Codex MCP server path is not supported; use codex app-server"
            )
    found = shutil.which(parts[0]) or parts[0]
    if any("freebuff" in path.casefold() for path in (parts[0], found, os.path.realpath(found))):
        raise CodexAdapterError("freebuff is never used")
    return parts


def _normalize_codex_usage(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    token_usage = raw.get("tokenUsage") if isinstance(raw.get("tokenUsage"), dict) else raw
    last = token_usage.get("last") if isinstance(token_usage.get("last"), dict) else token_usage
    total = token_usage.get("total") if isinstance(token_usage.get("total"), dict) else {}
    src = total or last
    mapping = {
        "inputTokens": "prompt",
        "input_tokens": "prompt",
        "prompt_tokens": "prompt",
        "outputTokens": "completion",
        "output_tokens": "completion",
        "completion_tokens": "completion",
        "cachedInputTokens": "cached",
        "cached_input_tokens": "cached",
        "totalTokens": "total",
        "total_tokens": "total",
    }
    usage: dict[str, int] = {}
    for src_key, dst_key in mapping.items():
        val = src.get(src_key)
        if isinstance(val, int) and not isinstance(val, bool):
            usage[dst_key] = val
    if ("prompt" in usage or "completion" in usage) and "total" not in usage:
        usage["total"] = usage.get("prompt", 0) + usage.get("completion", 0)
    return usage


def _extract_thread_id(result: dict[str, Any]) -> str:
    thread = result.get("thread")
    if isinstance(thread, dict) and thread.get("id"):
        return str(thread["id"])
    for key in ("threadId", "thread_id", "sessionId", "session_id"):
        if result.get(key):
            return str(result[key])
    return ""


def _extract_turn_id(result: dict[str, Any]) -> str:
    turn = result.get("turn")
    if isinstance(turn, dict) and turn.get("id"):
        return str(turn["id"])
    for key in ("turnId", "turn_id"):
        if result.get(key):
            return str(result[key])
    return ""


def _is_approval_method(method: str) -> bool:
    lowered = method.casefold()
    return "requestapproval" in lowered or lowered in ("execcommandapproval", "applypatchapproval")


class CodexAppServerAdapter:
    """Newline-delimited JSON-RPC stdio client for ``codex app-server``."""

    def __init__(
        self,
        *,
        command: Sequence[str] = DEFAULT_CODEX_COMMAND,
        model: str | None = None,
        approval_policy: str = "untrusted",
        sandbox: str = "workspace-write",
        timeout_s: float = 300.0,
        env: Mapping[str, str] | None = None,
        auth_file: Path | str | None = None,
    ) -> None:
        self.command = _validate_codex_command(command)
        self.model = str(model or "").strip()
        self.approval_policy = str(approval_policy or "untrusted").strip()
        self.sandbox = str(sandbox or "workspace-write").strip()
        self.timeout_s = max(0.05, float(timeout_s))
        self.env = dict(env or {})
        self.auth_file = (
            Path(auth_file).expanduser() if auth_file is not None else DEFAULT_CODEX_AUTH_FILE
        )

    def probe(self) -> CapabilityManifest:
        """Report capabilities of the Codex App Server stdio adapter."""
        return CapabilityManifest(
            provider="codex_app_server",
            display_name="Codex App Server",
            streaming=True,
            resume=True,
            approvals=True,
            cancellation=True,
            usage_reporting=True,
            tool_calls=True,
            structured_output=True,
            profiles=("codex_app_server",),
            transport="jsonrpc-stdio",
            extra={"mcp_server_removed": True},
        )

    def auth_status(self) -> AuthStatus:
        """Check local Codex auth state without exposing tokens."""
        for source_name, source in (("explicit env", self.env), ("environment", os.environ)):
            for var in CODEX_ENV_VARS:
                if str(source.get(var) or "").strip():
                    return AuthStatus(
                        authenticated=True,
                        profile="codex_app_server",
                        method="api_key" if var == "OPENAI_API_KEY" else "oauth",
                        detail=f"Codex credentials present via {source_name} ({var})",
                    )
        try:
            payload = json.loads(self.auth_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
        if isinstance(payload, dict):
            tokens = payload.get("tokens") if isinstance(payload.get("tokens"), dict) else {}
            if str(tokens.get("access_token") or payload.get("access_token") or payload.get("OPENAI_API_KEY") or "").strip():
                return AuthStatus(
                    authenticated=True,
                    profile="codex_app_server",
                    method="oauth",
                    detail=f"Codex auth file present ({self.auth_file})",
                )
        return AuthStatus(
            authenticated=False,
            profile="codex_app_server",
            method="none",
            detail="no Codex credentials found",
        )

    def _build_child_env(self) -> tuple[dict[str, str], list[str]]:
        merged = {**os.environ, **self.env}
        child_env = childenv.scrubbed(merged, extra=("CODEX_HOME",))
        secrets: list[str] = []
        for var in (*CODEX_ENV_VARS, "CODEX_ACCOUNT_ID"):
            val = str(self.env.get(var) or "").strip()
            if val:
                child_env[var] = val
                secrets.append(val)
            else:
                ambient = str(os.environ.get(var) or "").strip()
                if ambient:
                    secrets.append(ambient)
        for key, value in self.env.items():
            if key not in child_env:
                child_env[key] = value
        return child_env, secrets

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
        """Execute one turn against ``codex app-server`` over JSON-RPC stdio."""
        del kwargs
        work_dir = Path(cwd).resolve()
        if not work_dir.is_dir():
            raise CodexAdapterError(f"cwd {work_dir} is not a directory")
        effective_timeout = self.timeout_s if timeout_s is None else max(0.05, float(timeout_s))
        run_id = f"codex-{uuid.uuid4().hex[:12]}"
        requested_session = str(session_id or "").strip()
        child_env, secrets = self._build_child_env()

        collector = EventCollector(run_id, secrets, on_event)
        collector.session_id = requested_session
        chunks: list[str] = []
        total_chars = 0
        tools_seen: list[str] = []
        refused: list[str] = []
        sources: list[dict[str, Any]] = []
        usage: dict[str, int] = {}
        active_turn = ""
        timed_out = False
        cancelled = False
        turn_done = False
        turn_error = ""
        stop_reason = ""

        if cancel is not None and cancel.is_set():
            collector.emit("run.cancelled", error="cancelled before launch")
            return ProviderRunResult(
                ok=False,
                provider="codex_app_server",
                profile="codex_app_server",
                run_id=run_id,
                session_id=collector.session_id,
                stop_reason="cancelled",
                events=tuple(collector.events),
                error="cancelled before launch",
                cancelled=True,
            )

        try:
            process = subprocess.Popen(
                list(self.command),
                cwd=str(work_dir),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=child_env,
                start_new_session=True,
                close_fds=True,
            )
        except FileNotFoundError as exc:
            raise CodexAdapterError(f"{self.command[0]} is not installed") from exc
        except (OSError, ValueError) as exc:
            raise CodexAdapterError(f"{self.command[0]} could not start: {exc}") from exc

        lines: queue.Queue[Any] = queue.Queue()
        tail = StreamTail(STDERR_TAIL)
        reader = threading.Thread(
            target=read_ndjson_lines,
            args=(process.stdout, lines),
            kwargs={"error_factory": CodexAdapterError},
            name="codex-stdout",
            daemon=True,
        )
        drainer = threading.Thread(target=drain_stream, args=(process.stderr, tail), name="codex-stderr", daemon=True)
        reader.start()
        drainer.start()

        deadline = time.monotonic() + effective_timeout
        done = threading.Event()
        next_id = 0

        def send(message: dict[str, Any]) -> None:
            if process.stdin is None:
                raise CodexAdapterError("Codex stdin is unavailable")
            line = json.dumps(message, default=str) + "\n"
            try:
                process.stdin.write(line.encode("utf-8"))
                process.stdin.flush()
            except (OSError, ValueError) as exc:
                raise CodexAdapterError("Codex stopped reading input") from exc

        def request(method: str, params: dict[str, Any]) -> int:
            nonlocal next_id
            next_id += 1
            send({"jsonrpc": "2.0", "id": next_id, "method": method, "params": params})
            return next_id

        def watch() -> None:
            nonlocal timed_out, cancelled
            while not done.wait(0.02):
                if cancel is not None and cancel.is_set():
                    cancelled = True
                    if collector.session_id:
                        with contextlib.suppress(CodexAdapterError):
                            send(
                                {
                                    "jsonrpc": "2.0",
                                    "method": "turn/interrupt",
                                    "params": {"threadId": collector.session_id, "turnId": active_turn},
                                }
                            )
                        time.sleep(0.05)
                    with contextlib.suppress(OSError, ValueError):
                        stop_process_group(process)
                    return
                if time.monotonic() >= deadline:
                    timed_out = True
                    with contextlib.suppress(OSError, ValueError):
                        stop_process_group(process)
                    return

        watcher = threading.Thread(target=watch, name="codex-watch", daemon=True)
        watcher.start()

        def append_delta(delta: str, raw_type: str) -> None:
            nonlocal total_chars
            if not delta:
                return
            total_chars += len(delta)
            if total_chars > MAX_TEXT_CHARS:
                raise CodexAdapterError(f"Codex output exceeded {MAX_TEXT_CHARS} characters")
            safe_delta = redact_sensitive(delta, secrets)
            chunks.append(safe_delta)
            collector.emit("message.delta", text=safe_delta, raw_type=raw_type)

        def handle_server_request(message: dict[str, Any]) -> None:
            method = str(message.get("method") or "")
            rid = message.get("id")
            params = message.get("params") if isinstance(message.get("params"), dict) else {}
            if not _is_approval_method(method):
                send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}})
                return

            tool_name = str(
                params.get("toolName")
                or params.get("tool_name")
                or ("fileChange" if "filechange" in method.casefold() or "patch" in method.casefold() else "commandExecution")
            )
            command_str = str(params.get("command") or "")
            tool_input = {k: v for k, v in params.items() if k not in ("threadId", "turnId")}
            approval_id = str(params.get("itemId") or params.get("callId") or f"ap-{collector.seq + 1}")
            allowed, digest, reason, _proposed = evaluate_approval(
                approval_fn,
                provider="codex_app_server",
                tool_name=tool_name,
                tool_input=tool_input,
                approval_id=approval_id,
                cwd=params.get("cwd") or work_dir,
                action_kind=str(params.get("action_kind") or "tool_use"),
                recipients=params.get("recipients") or (),
                content=str(params.get("content") or ""),
                summary=str(params.get("reason") or params.get("summary") or tool_name),
                command=command_str,
                destination=str(params.get("destination") or ""),
            )
            collector.emit(
                "approval.requested",
                tool_name=tool_name,
                tool_input=tool_input,
                approval_id=approval_id,
                action_digest=digest,
                raw_type=method,
            )
            if not allowed and tool_name:
                refused.append(tool_name)
            decision = "allow" if allowed else "deny"
            collector.emit(
                "approval.decided",
                tool_name=tool_name,
                approval_id=approval_id,
                action_digest=digest,
                decision=decision,
                data={"reason": reason},
                raw_type=method,
            )
            send({"jsonrpc": "2.0", "id": rid, "result": {"decision": "accept" if allowed else "decline"}})

        def handle_notification(method: str, params: dict[str, Any]) -> None:
            nonlocal turn_done, turn_error, stop_reason
            if method in ("item/agentMessage/delta", "agentMessage/delta", "message/delta"):
                append_delta(str(params.get("delta") or params.get("text") or ""), method)
            elif method == "item/started":
                item = params.get("item") if isinstance(params.get("item"), dict) else {}
                itype = str(item.get("type") or "")
                if itype and itype != "agentMessage":
                    tname = str(item.get("tool") or item.get("command") or itype)
                    if tname not in tools_seen:
                        tools_seen.append(tname)
                    collector.emit(
                        "tool.requested",
                        tool_name=tname,
                        tool_call_id=str(item.get("id") or ""),
                        tool_input=dict(item),
                        raw_type=method,
                    )
            elif method == "item/completed":
                item = params.get("item") if isinstance(params.get("item"), dict) else {}
                if str(item.get("type") or "") == "agentMessage":
                    text = str(item.get("text") or "")
                    if text and not chunks:
                        append_delta(text, method)
                    full = "".join(chunks) or text
                    if full:
                        collector.emit("message.completed", text=full, raw_type=method)
            elif method in ("thread/tokenUsage/updated", "turn/usage", "usage/updated"):
                parsed = _normalize_codex_usage(params)
                if parsed:
                    usage.update(parsed)
                    collector.emit("usage.updated", usage=dict(usage), raw_type=method)
            elif method in ("source/attributed", "attribution"):
                src_list = params.get("sources")
                cleaned = tuple(dict(s) for s in src_list if isinstance(s, dict)) if isinstance(src_list, list) else (dict(params),)
                sources.extend(cleaned)
                collector.emit("source.attributed", sources=cleaned, raw_type=method)
            elif method == "turn/completed":
                turn = params.get("turn") if isinstance(params.get("turn"), dict) else params
                status = str(turn.get("status") or "completed").casefold()
                parsed = _normalize_codex_usage(params.get("usage") or turn.get("usage"))
                if parsed:
                    usage.update(parsed)
                    collector.emit("usage.updated", usage=dict(usage), raw_type=method)
                if status == "interrupted":
                    stop_reason = "cancelled"
                    turn_error = "interrupted"
                elif status == "failed":
                    err_obj = turn.get("error")
                    msg = str(err_obj.get("message") or err_obj) if isinstance(err_obj, dict) else str(err_obj or "turn failed")
                    turn_error = redact_sensitive(msg, secrets)
                    stop_reason = "error"
                else:
                    stop_reason = "end_turn"
                turn_done = True
            elif method in ("turn/failed", "error"):
                err_obj = params.get("error")
                msg = str(err_obj.get("message") or err_obj) if isinstance(err_obj, dict) else str(params.get("message") or err_obj or "turn failed")
                turn_error = redact_sensitive(msg, secrets)
                stop_reason = "error"
                turn_done = True

        class _Aborted(Exception):
            pass

        class _Crash(Exception):
            pass

        class _RpcFailure(Exception):
            pass

        def wait_for(expected_id: int | None) -> dict[str, Any]:
            while True:
                if cancel is not None and cancel.is_set():
                    raise _Aborted("cancelled")
                if time.monotonic() >= deadline:
                    raise _Aborted("timeout")
                try:
                    item = lines.get(timeout=0.05)
                except queue.Empty:
                    if expected_id is None and turn_done:
                        return {}
                    continue
                if item is STREAM_EOF:
                    if cancel is not None and cancel.is_set():
                        raise _Aborted("cancelled")
                    if time.monotonic() >= deadline:
                        raise _Aborted("timeout")
                    drainer.join(timeout=1.5)
                    raise _Crash(redact_sensitive(tail.text(), secrets) or "Codex exited before answering")
                if isinstance(item, CodexAdapterError):
                    raise item
                try:
                    message = json.loads(item)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(message, dict):
                    continue
                method = message.get("method")
                if isinstance(method, str):
                    if message.get("id") is None:
                        handle_notification(method, message.get("params") or {})
                        if expected_id is None and turn_done:
                            return {}
                    else:
                        handle_server_request(message)
                    continue
                if "id" not in message or ("result" not in message and "error" not in message):
                    continue
                if expected_id is not None and message.get("id") == expected_id:
                    if "error" in message:
                        err = message["error"]
                        msg = str(err.get("message") if isinstance(err, dict) else err)
                        raise _RpcFailure(redact_sensitive(msg, secrets))
                    res = message.get("result")
                    return res if isinstance(res, dict) else {}

        failure_reason = ""
        try:
            try:
                wait_for(request("initialize", {"clientInfo": {"name": "faraday", "title": "Faraday", "version": "1.0"}}))
                send({"jsonrpc": "2.0", "method": "initialized", "params": {}})

                if requested_session:
                    try:
                        res = wait_for(request("thread/resume", {"threadId": requested_session, "cwd": str(work_dir)}))
                    except _RpcFailure as exc:
                        collector.emit("run.failed", error=str(exc))
                        return ProviderRunResult(
                            ok=False,
                            provider="codex_app_server",
                            profile="codex_app_server",
                            run_id=run_id,
                            session_id=requested_session,
                            stop_reason="missing_session",
                            events=tuple(collector.events),
                            error=str(exc),
                        )
                    collector.session_id = _extract_thread_id(res) or requested_session
                else:
                    thread_params: dict[str, Any] = {
                        "cwd": str(work_dir),
                        "approvalPolicy": self.approval_policy,
                        "sandbox": self.sandbox,
                    }
                    if self.model:
                        thread_params["model"] = self.model
                    res = wait_for(request("thread/start", thread_params))
                    collector.session_id = _extract_thread_id(res)
                    if not collector.session_id:
                        raise _Crash("Codex did not return a threadId")

                turn_params: dict[str, Any] = {
                    "threadId": collector.session_id,
                    "input": [{"type": "text", "text": prompt}],
                    "cwd": str(work_dir),
                }
                if self.model:
                    turn_params["model"] = self.model
                turn_res = wait_for(request("turn/start", turn_params))
                active_turn = _extract_turn_id(turn_res)
                collector.emit("run.started", raw_type="turn/start")
                if turn_res.get("status") == "completed" or turn_res.get("text"):
                    if turn_res.get("text") and not chunks:
                        append_delta(str(turn_res["text"]), "turn/start")
                    turn_done = True
                    stop_reason = "end_turn"
                if not turn_done:
                    wait_for(None)
            except _Aborted as exc:
                failure_reason = str(exc)
                if failure_reason == "cancelled":
                    cancelled = True
                else:
                    timed_out = True
            except (_Crash, _RpcFailure) as exc:
                failure_reason = str(exc)
            except CodexAdapterError as exc:
                failure_reason = redact_sensitive(str(exc), secrets)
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

        if cancelled or stop_reason == "cancelled":
            collector.emit("run.cancelled", error="cancelled")
            return ProviderRunResult(
                ok=False,
                provider="codex_app_server",
                profile="codex_app_server",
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
            collector.emit("run.failed", error=err_msg)
            return ProviderRunResult(
                ok=False,
                provider="codex_app_server",
                profile="codex_app_server",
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

        err_msg = turn_error or failure_reason
        if err_msg:
            collector.emit("run.failed", error=err_msg)
            return ProviderRunResult(
                ok=False,
                provider="codex_app_server",
                profile="codex_app_server",
                run_id=run_id,
                session_id=collector.session_id,
                text="".join(chunks),
                stop_reason=stop_reason or "error",
                events=tuple(collector.events),
                tools=tuple(tools_seen),
                refused=tuple(refused),
                usage=usage,
                sources=tuple(sources),
                error=err_msg,
                exit_code=exit_code,
            )

        full_text = "".join(chunks)
        if full_text and not any(ev.type == "message.completed" for ev in collector.events):
            collector.emit("message.completed", text=full_text, raw_type="turn/completed")
        collector.emit("run.completed", text=full_text, raw_type="turn/completed")
        return ProviderRunResult(
            ok=True,
            provider="codex_app_server",
            profile="codex_app_server",
            run_id=run_id,
            session_id=collector.session_id,
            text=full_text,
            stop_reason=stop_reason or "end_turn",
            events=tuple(collector.events),
            tools=tuple(tools_seen),
            refused=tuple(refused),
            usage=usage,
            sources=tuple(sources),
            exit_code=exit_code,
        )


@dataclass(frozen=True)
class GrokReply:
    """Stateless response returned by ``GrokModelProvider``."""

    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    finish_reason: str = ""
    model: str = ""
    truncated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "tool_calls": list(self.tool_calls),
            "usage": dict(self.usage),
            "finish_reason": self.finish_reason,
            "model": self.model,
            "truncated": self.truncated,
        }


def _normalize_grok_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    allowed = {"role", "content", "tool_calls", "tool_call_id", "name"}
    out: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, Mapping):
            raise GrokProviderError("each message must be a mapping")
        item = {k: v for k, v in message.items() if k in allowed}
        if "role" not in item:
            raise GrokProviderError("message is missing 'role'")
        if item.get("content") is None:
            item["content"] = ""
        out.append(item)
    return out


def _parse_grok_tool_calls(raw_calls: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_calls, list):
        return []
    parsed: list[dict[str, Any]] = []
    for entry in raw_calls:
        if not isinstance(entry, dict):
            continue
        function = entry.get("function") if isinstance(entry.get("function"), dict) else entry
        name = str(function.get("name") or "").strip()
        if not name:
            continue
        raw_args = function.get("arguments", {})
        if isinstance(raw_args, str):
            try:
                arguments = json.loads(raw_args) if raw_args.strip() else {}
            except ValueError:
                arguments = {}
        elif isinstance(raw_args, dict):
            arguments = dict(raw_args)
        else:
            arguments = {}
        if not isinstance(arguments, dict):
            arguments = {}
        parsed.append({"id": str(entry.get("id") or ""), "type": "function", "name": name, "arguments": arguments})
    return parsed


class GrokModelProvider:
    """Opt-in, strictly stateless OpenAI-compatible xAI Grok chat/tool-calling client."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        api_key: str | None = None,
        api_key_env: str = DEFAULT_XAI_KEY_ENV,
        model: str = DEFAULT_GROK_MODEL,
        base_url: str = DEFAULT_XAI_BASE_URL,
        timeout_s: float = 60.0,
        temperature: float = 0.1,
        max_tokens: int | None = None,
        transport: Callable[[urllib.request.Request, float], Any] | None = None,
        opener: Any = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.enabled = bool(enabled)
        self._explicit_api_key = api_key
        self.api_key_env = str(api_key_env or DEFAULT_XAI_KEY_ENV).strip()
        self.model = str(model or DEFAULT_GROK_MODEL).strip()
        self.base_url = str(base_url or DEFAULT_XAI_BASE_URL).rstrip("/")
        if not self.base_url.startswith(("https://", "http://")):
            raise GrokProviderError("xAI Grok base_url must be an http(s) URL")
        if not self.model:
            raise GrokProviderError("xAI Grok model must be non-empty")
        self.timeout_s = max(0.5, float(timeout_s))
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens) if max_tokens is not None else None
        self._transport = transport
        self._opener = opener
        self._env = dict(env or {})

    def _resolve_key(self) -> str:
        if self._explicit_api_key and self._explicit_api_key.strip():
            return self._explicit_api_key.strip()
        if self.api_key_env:
            if str(self._env.get(self.api_key_env) or "").strip():
                return str(self._env[self.api_key_env]).strip()
            ambient = str(os.environ.get(self.api_key_env) or "").strip()
            if ambient:
                return ambient
        return ""

    def probe(self) -> CapabilityManifest:
        """Report capabilities for the xAI Grok stateless model provider."""
        return CapabilityManifest(
            provider="xai_grok",
            display_name="xAI Grok",
            streaming=False,
            resume=False,
            approvals=False,
            cancellation=True,
            usage_reporting=True,
            tool_calls=True,
            structured_output=True,
            profiles=("xai_grok",),
            transport="http-openai-compat",
            extra={
                "enabled": self.enabled,
                "stateless": True,
                "local_tool_execution": False,
                "base_url": self.base_url,
            },
        )

    def auth_status(self) -> AuthStatus:
        """Report opt-in and API key status without exposing credentials."""
        if not self.enabled:
            return AuthStatus(
                authenticated=False,
                profile="xai_grok",
                method="disabled",
                detail="xAI Grok provider is disabled (opt-in required: enabled=True)",
            )
        key = self._resolve_key()
        if key:
            return AuthStatus(
                authenticated=True,
                profile="xai_grok",
                method="api_key",
                detail=f"xAI API key configured ({self.api_key_env})",
            )
        return AuthStatus(
            authenticated=False,
            profile="xai_grok",
            method="api_key",
            detail=f"missing xAI API key ({self.api_key_env})",
        )

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] = (),
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tool_choice: str | Mapping[str, Any] | None = None,
        on_delta: Callable[[str], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> GrokReply:
        """Send one strictly stateless chat/tool-calling completion request to xAI."""
        if not self.enabled:
            raise GrokProviderError("xAI Grok provider is disabled by default; opt in with enabled=True")
        if cancel is not None and cancel.is_set():
            raise GrokProviderError("cancelled before xAI Grok request")

        api_key = self._resolve_key()
        if not api_key:
            raise GrokProviderError(f"xAI Grok API key is missing ({self.api_key_env})")

        target_model = str(model or self.model).strip()
        if not target_model:
            raise GrokProviderError("xAI Grok model must be non-empty")

        payload: dict[str, Any] = {
            "model": target_model,
            "messages": _normalize_grok_messages(messages),
            "stream": False,
            "temperature": self.temperature if temperature is None else float(temperature),
        }
        effective_max_tokens = self.max_tokens if max_tokens is None else int(max_tokens)
        if effective_max_tokens is not None:
            payload["max_tokens"] = effective_max_tokens
        if tools:
            payload["tools"] = [dict(t) for t in tools]
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice

        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )

        try:
            raw_body = self._perform_request(request)
        except GrokProviderError:
            raise
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read(2000).decode("utf-8", errors="replace").strip()
            except (OSError, ValueError):
                detail = ""
            safe_detail = redact_sensitive(detail or str(exc.reason), (api_key,))
            raise GrokProviderError(f"xAI Grok returned HTTP {exc.code}: {safe_detail}") from exc
        except (OSError, urllib.error.URLError) as exc:
            safe_err = redact_sensitive(str(exc), (api_key,))
            raise GrokProviderError(f"xAI Grok request failed: {safe_err}") from exc

        if cancel is not None and cancel.is_set():
            raise GrokProviderError("cancelled after xAI Grok response")

        try:
            data = json.loads(raw_body) if isinstance(raw_body, (str, bytes)) else raw_body
        except ValueError as exc:
            raise GrokProviderError(f"xAI Grok returned invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise GrokProviderError("xAI Grok response must be a JSON object")
        if data.get("error"):
            safe_err = redact_sensitive(str(data["error"]), (api_key,))
            raise GrokProviderError(f"xAI Grok error: {safe_err}")

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise GrokProviderError("xAI Grok response contained no choices")
        first = choices[0]
        message = first.get("message") if isinstance(first.get("message"), dict) else {}
        text = str(message.get("content") or "")
        finish_reason = str(first.get("finish_reason") or "")
        tool_calls = _parse_grok_tool_calls(message.get("tool_calls"))

        raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        usage: dict[str, int] = {}
        if isinstance(raw_usage.get("prompt_tokens"), int):
            usage["prompt"] = raw_usage["prompt_tokens"]
        if isinstance(raw_usage.get("completion_tokens"), int):
            usage["completion"] = raw_usage["completion_tokens"]
        if isinstance(raw_usage.get("total_tokens"), int):
            usage["total"] = raw_usage["total_tokens"]
        elif "prompt" in usage or "completion" in usage:
            usage["total"] = usage.get("prompt", 0) + usage.get("completion", 0)

        if text and on_delta is not None:
            on_delta(text)

        return GrokReply(
            text=text,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=finish_reason,
            model=str(data.get("model") or target_model),
            truncated=finish_reason == "length",
        )

    def _perform_request(self, request: urllib.request.Request) -> str | bytes | dict[str, Any]:
        if self._transport is not None:
            resp = self._transport(request, self.timeout_s)
        elif self._opener is not None:
            resp = self._opener.open(request, timeout=self.timeout_s)
        else:
            resp = urllib.request.urlopen(request, timeout=self.timeout_s)

        if isinstance(resp, (str, bytes, dict)):
            return resp
        with resp:
            return resp.read()


__all__ = [
    "CodexAdapterError",
    "CodexAppServerAdapter",
    "DEFAULT_CODEX_COMMAND",
    "DEFAULT_GROK_MODEL",
    "DEFAULT_XAI_BASE_URL",
    "GrokModelProvider",
    "GrokProviderError",
    "GrokReply",
]

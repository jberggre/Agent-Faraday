"""Ask another AI tool over the Agent Client Protocol (ACP), as its client.

`ask` starts one agent program with no shell, speaks the same newline-delimited
JSON-RPC that `acp.serve` answers, and drives a single prompt to completion. The
child gets `childenv.scrubbed`, never a `freebuff`, and is stopped with
`workbench.procs.stop_process_group` on every exit path.
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import childenv
from .workbench.procs import stop_process_group

AGENTS: dict[str, tuple[str, ...]] = {
    "gemini": ("gemini", "--acp"),
    "antigravity": ("agy", "acp"),
    "opencode": ("opencode", "acp"),
    "copilot": ("copilot", "--acp"),
    "hermes": ("hermes", "acp"),
}

MAX_TEXT_CHARS = 200_000
MAX_LINE_BYTES = 2_000_000
STDERR_TAIL = 4_000

_EOF = object()


class AcpError(RuntimeError):
    """The outside agent could not be asked; the message is safe to show."""


@dataclass(frozen=True)
class AcpReply:
    text: str
    stop_reason: str
    agent: str
    refused: tuple[str, ...]
    tools: tuple[str, ...]
    session_id: str = ""


class _Tail:
    """The last `limit` bytes a child wrote to stderr."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.data = bytearray()
        self.lock = threading.Lock()

    def add(self, chunk: bytes) -> None:
        with self.lock:
            self.data.extend(chunk)
            if len(self.data) > self.limit:
                del self.data[: len(self.data) - self.limit]

    def text(self) -> str:
        with self.lock:
            return bytes(self.data).decode("utf-8", errors="replace").strip()


def _drain(stream: object, tail: _Tail) -> None:
    try:
        while True:
            chunk = stream.read(4096)  # type: ignore[attr-defined]
            if not chunk:
                return
            tail.add(chunk)
    except (OSError, ValueError):
        return


def _read_lines(stream: object, lines: queue.Queue) -> None:
    try:
        while True:
            raw = stream.readline(MAX_LINE_BYTES + 1)  # type: ignore[attr-defined]
            if not raw:
                lines.put(_EOF)
                return
            data = raw[:-1] if raw.endswith(b"\n") else raw
            if len(data) > MAX_LINE_BYTES:
                lines.put(AcpError(f"the agent sent a line over {MAX_LINE_BYTES} bytes"))
                return
            lines.put(data.decode("utf-8", errors="replace"))
    except (OSError, ValueError):
        lines.put(_EOF)


def _safe_close(stream: object) -> None:
    if stream is None:
        return
    with contextlib.suppress(OSError, ValueError):
        stream.close()  # type: ignore[attr-defined]


def ask(
    argv: Sequence[str],
    prompt: str,
    cwd: Path,
    *,
    timeout_s: float = 300.0,
    cancel: threading.Event | None = None,
    on_text: Callable[[str], None] | None = None,
    env: dict[str, str] | None = None,
    session_id: str | None = None,
    on_permission: Callable[[dict[str, Any]], str | None] | None = None,
) -> AcpReply:
    """Run one prompt through an ACP agent; the child is always gone on return."""
    command = [str(part) for part in argv]
    if not command:
        raise AcpError("no agent command was given")
    name = Path(command[0]).name
    child_env = childenv.scrubbed({**os.environ, **(env or {})})
    # The owner's account is struck for automated use, so a link to it counts too.
    found = shutil.which(command[0], path=child_env.get("PATH")) or command[0]
    if any("freebuff" in path.casefold() for path in (command[0], found, os.path.realpath(found))):
        raise AcpError("freebuff is never used")
    cwd = Path(cwd).resolve()
    if cancel is not None and cancel.is_set():
        raise AcpError("cancelled")

    try:
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env,
            start_new_session=True,
            close_fds=True,
        )
    except FileNotFoundError as exc:
        raise AcpError(f"{name} is not installed") from exc
    except (OSError, ValueError) as exc:
        raise AcpError(f"{name} could not start: {exc}") from exc

    lines: queue.Queue = queue.Queue()
    tail = _Tail(STDERR_TAIL)
    reader = threading.Thread(
        target=_read_lines, args=(process.stdout, lines), name="acp-stdout", daemon=True
    )
    drainer = threading.Thread(
        target=_drain, args=(process.stderr, tail), name="acp-stderr", daemon=True
    )
    reader.start()
    drainer.start()

    chunks: list[str] = []
    total = 0
    refused: list[str] = []
    tools: list[str] = []
    active_session_id = ""
    finished = False
    next_id = 0
    deadline = time.monotonic() + max(float(timeout_s), 0.0)

    done = threading.Event()

    def watch() -> None:
        # A write blocks while the agent is not reading; only ending the agent frees it.
        while not done.wait(0.05):
            if time.monotonic() >= deadline or (cancel is not None and cancel.is_set()):
                with contextlib.suppress(Exception):
                    stop_process_group(process)
                return

    watcher = threading.Thread(target=watch, name="acp-watch", daemon=True)
    watcher.start()

    def send(message: dict) -> None:
        line = json.dumps(message, default=str) + "\n"
        try:
            process.stdin.write(line.encode("utf-8"))  # type: ignore[union-attr]
            process.stdin.flush()  # type: ignore[union-attr]
        except (OSError, ValueError) as exc:
            check_abort()
            raise AcpError(f"{name} stopped reading input") from exc

    def request(method: str, params: dict) -> int:
        nonlocal next_id
        next_id += 1
        send({"jsonrpc": "2.0", "id": next_id, "method": method, "params": params})
        return next_id

    def check_abort() -> None:
        if cancel is not None and cancel.is_set():
            raise AcpError("cancelled")
        if time.monotonic() >= deadline:
            raise AcpError("timed out waiting for the agent")

    def update(params: dict) -> None:
        nonlocal total
        body = params.get("update")
        if not isinstance(body, dict):
            return
        kind = str(body.get("sessionUpdate") or "")
        if kind == "agent_message_chunk":
            content = body.get("content")
            if not isinstance(content, dict) or str(content.get("type") or "") != "text":
                return
            text = content.get("text")
            if not isinstance(text, str) or not text:
                return
            total += len(text)
            if total > MAX_TEXT_CHARS:
                raise AcpError(f"the agent's reply is over {MAX_TEXT_CHARS} characters")
            chunks.append(text)
            if on_text is not None:
                on_text(text)
        elif kind in ("tool_call", "tool_call_update"):
            title = body.get("title")
            if isinstance(title, str) and title and title not in tools:
                tools.append(title)

    def handle_request(message: dict) -> None:
        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        if method == "session/request_permission":
            tool_call = params.get("toolCall")
            title = str(tool_call.get("title") or "") if isinstance(tool_call, dict) else ""
            options = params.get("options")
            options = options if isinstance(options, list) else []
            valid_options = {
                str(opt.get("optionId") or ""): str(opt.get("kind") or "")
                for opt in options
                if isinstance(opt, dict) and str(opt.get("optionId") or "")
            }

            chosen = ""
            chosen_kind = ""
            if on_permission is not None:
                try:
                    picked = on_permission(params)
                except Exception:  # noqa: BLE001 - fail closed on permission bridge error
                    picked = None
                if isinstance(picked, str) and picked in valid_options:
                    chosen = picked
                    chosen_kind = valid_options[picked]

            if not chosen:
                for wanted in ("reject_once", "reject_always"):
                    for option in options:
                        if isinstance(option, dict) and str(option.get("kind") or "") == wanted:
                            chosen = str(option.get("optionId") or "")
                            chosen_kind = wanted
                            break
                    if chosen:
                        break
                if title:
                    refused.append(title)
            elif chosen_kind.startswith("reject") and title:
                refused.append(title)

            if chosen:
                result = {"outcome": {"outcome": "selected", "optionId": chosen}}
            else:
                result = {"outcome": {"outcome": "cancelled"}}
            send({"jsonrpc": "2.0", "id": request_id, "result": result})
            return
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32601, "message": f"method not found: {method}"},
            }
        )

    def wait_for(request_id: int) -> dict:
        while True:
            check_abort()
            try:
                item = lines.get(timeout=0.05)
            except queue.Empty:
                continue
            if item is _EOF:
                check_abort()
                drainer.join(timeout=2.0)
                detail = tail.text()
                reason = f"{name} exited before answering"
                raise AcpError(f"{reason}: {detail}" if detail else reason)
            if isinstance(item, AcpError):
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
                    if method == "session/update":
                        update(message.get("params") or {})
                    continue
                handle_request(message)
                continue
            if "id" not in message or (
                "result" not in message and "error" not in message
            ):
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message.get("error")
                text = error.get("message") if isinstance(error, dict) else str(error)
                raise AcpError(f"{name} refused the request: {text}")
            result = message.get("result")
            return result if isinstance(result, dict) else {}

    try:
        try:
            result = wait_for(
                request("initialize", {
                    "protocolVersion": 1,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False},
                        "terminal": False,
                    },
                })
            )
            version = result.get("protocolVersion")
            if version is not None and version != 1:
                raise AcpError(f"{name} speaks unsupported protocol version {version!r}")
            info = result.get("agentInfo")
            agent_name = (
                str(info.get("name")) if isinstance(info, dict) and info.get("name") else name
            )

            requested_session = str(session_id or "").strip()
            if requested_session:
                result = wait_for(
                    request("session/load", {"sessionId": requested_session, "cwd": str(cwd), "mcpServers": []})
                )
                active_session_id = str(result.get("sessionId") or requested_session)
            else:
                result = wait_for(
                    request("session/new", {"cwd": str(cwd), "mcpServers": []})
                )
                active_session_id = str(result.get("sessionId") or "")
            if not active_session_id:
                raise AcpError(f"{name} did not open a session")

            result = wait_for(
                request(
                    "session/prompt",
                    {"sessionId": active_session_id, "prompt": [{"type": "text", "text": prompt}]},
                )
            )
            finished = True
            stop_reason = str(result.get("stopReason") or "end_turn")
            return AcpReply(
                text="".join(chunks),
                stop_reason=stop_reason,
                agent=agent_name,
                refused=tuple(refused),
                tools=tuple(tools),
                session_id=active_session_id,
            )
        finally:
            if active_session_id and not finished:
                with contextlib.suppress(AcpError):
                    send({
                        "jsonrpc": "2.0",
                        "method": "session/cancel",
                        "params": {"sessionId": active_session_id},
                    })
    finally:
        done.set()
        watcher.join(timeout=5.0)
        with contextlib.suppress(Exception):
            stop_process_group(process)
        reader.join(timeout=2.0)
        drainer.join(timeout=2.0)
        _safe_close(process.stdin)
        _safe_close(process.stdout)
        _safe_close(process.stderr)

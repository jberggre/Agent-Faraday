"""Agent Client Protocol (ACP) over stdio, so an editor can drive a Faraday run.

JSON-RPC 2.0, one object per line. stdout carries protocol lines only; all
diagnostics go to stderr. The server reads stdin on the main thread and runs
at most one agent run per session in a worker thread, so a cancel notification
is read even while the run waits for the client's approval reply.
"""
from __future__ import annotations

import contextlib
import itertools
import json
import os
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from . import __version__, paths
from .workbench.errors import WorkbenchError
from .workbench.events import EventBus
from .workbench.runtime import AgentRuntime, RunRequest
from .workbench.store import WorkbenchStore
from .workbench.workspaces import WorkspaceError, WorkspaceService

TERMINAL = frozenset({"succeeded", "failed", "cancelled"})
TOOL_TEXT_LIMIT = 2000
PERMISSION_TEXT_LIMIT = 8000
BUSY_WAIT_S = 2.0  # a finished run frees its workspace a moment after it reports done

_TOOL_KIND = {
    "fs_read": "read",
    "fs_list": "read",
    "fs_glob": "read",
    "fs_view_image": "read",
    "fs_write": "edit",
    "fs_patch": "edit",
    "fs_multi_edit": "edit",
    "git_commit": "edit",
    "site_create": "edit",
    "commitment_add": "edit",
    "shell_run": "execute",
    "test_run": "execute",
    "proc_start": "execute",
    "proc_stop": "execute",
    "web_fetch": "fetch",
    "web_search": "search",
    "fs_search": "search",
    "session_search": "search",
    "memory_read": "search",
}

_KIND_BY_ACTION = {
    "read": "read",
    "write": "edit",
    "shell": "execute",
    "network": "fetch",
    "delegate": "other",
}


def _tool_kind(name: str, action: str = "") -> str:
    if name in _TOOL_KIND:
        return _TOOL_KIND[name]
    return _KIND_BY_ACTION.get(action, "other")


@dataclass
class _Session:
    acp_id: str
    workspace: str
    faraday_session_id: str = ""
    run_id: str = ""
    busy: bool = False
    cancel_requested: bool = False


class _Server:
    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        stdin: TextIO,
        stdout: TextIO,
        runtime: AgentRuntime | None,
        model_factory: Any = None,
        store_path: Any = None,
    ) -> None:
        self.cfg = cfg
        self.stdin = stdin
        self.stdout = stdout
        self.runtime = runtime or self._build_runtime(cfg, model_factory, store_path)
        self._sessions: dict[str, _Session] = {}
        self._waiters: dict[int, dict[str, Any]] = {}
        self._workers: set[threading.Thread] = set()
        self._ids = itertools.count(1)
        self._lock = threading.RLock()
        self._out_lock = threading.Lock()
        self._closing = False

    @staticmethod
    def _build_runtime(
        cfg: dict[str, Any], model_factory: Any, store_path: Any
    ) -> AgentRuntime:
        store = WorkbenchStore(store_path or paths.workbench_db())
        return AgentRuntime(
            cfg,
            store=store,
            bus=EventBus(store),
            model_factory=model_factory,
        )

    # -- transport ---------------------------------------------------------
    def _send(self, message: dict[str, Any]) -> None:
        line = json.dumps(message, default=str)
        with self._out_lock:
            try:
                self.stdout.write(line + "\n")
                self.stdout.flush()
            except (OSError, ValueError):
                return

    def _respond(self, request_id: Any, result: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "id": request_id, "result": result})

    def _error(self, request_id: Any, code: int, message: str) -> None:
        self._send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": code, "message": message},
            }
        )

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _chunk(self, session: _Session, text: str) -> None:
        self._notify(
            "session/update",
            {
                "sessionId": session.acp_id,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": str(text)},
                },
            },
        )

    # -- reader ------------------------------------------------------------
    def serve(self) -> int:
        try:
            for raw in self.stdin:
                try:
                    self._handle_line(raw)
                except Exception as exc:  # noqa: BLE001 - one bad line must not end the server
                    print(f"[faraday] acp: {type(exc).__name__}: {exc}", file=sys.stderr)
        except (OSError, ValueError):
            pass
        finally:
            self._shutdown()
        return 0

    def _handle_line(self, raw: str) -> None:
        line = raw.strip()
        if not line:
            return
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            self._error(None, -32700, "Parse error")
            return
        if not isinstance(message, dict):
            self._error(None, -32600, "a request must be one JSON object")
            return
        method = message.get("method")
        if isinstance(method, str):
            if method == "session/cancel":
                self._cancel_notification(message)
                return
            request_id = message.get("id")
            if request_id is None:
                return  # notifications never get a reply
            params = message.get("params")
            params = params if isinstance(params, dict) else {}
            if method == "initialize":
                self._initialize(request_id)
            elif method == "session/new":
                self._new_session(request_id, params)
            elif method == "session/prompt":
                self._prompt(request_id, params)
            else:
                self._error(request_id, -32601, f"unknown method {method!r}")
            return
        if "id" in message and ("result" in message or "error" in message):
            self._reply_from_client(message)

    def _reply_from_client(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        if not isinstance(request_id, int) or isinstance(request_id, bool):
            return
        with self._lock:
            waiter = self._waiters.get(request_id)
        if waiter is None:
            return
        waiter["message"] = message
        waiter["event"].set()

    # -- methods -----------------------------------------------------------
    def _initialize(self, request_id: Any) -> None:
        self._respond(
            request_id,
            {
                "protocolVersion": 1,
                "agentInfo": {
                    "name": "faraday",
                    "title": "Faraday",
                    "version": __version__,
                },
                "agentCapabilities": {
                    "loadSession": False,
                    "promptCapabilities": {
                        "image": False,
                        "audio": False,
                        "embeddedContext": True,
                    },
                },
                "authMethods": [],
            },
        )

    def _new_session(self, request_id: Any, params: dict[str, Any]) -> None:
        try:
            workspace = self._resolve_cwd(params.get("cwd"))
        except (WorkspaceError, WorkbenchError, OSError, ValueError) as exc:
            self._error(request_id, -32602, str(exc))
            return
        acp_id = f"sess-{uuid.uuid4().hex}"
        with self._lock:
            self._sessions[acp_id] = _Session(acp_id, workspace)
        self._respond(request_id, {"sessionId": acp_id})

    def _resolve_cwd(self, cwd: Any) -> str:
        text = str(cwd or "").strip()
        if not text:
            raise WorkspaceError("workspace is required")
        if not os.path.isabs(text):
            raise WorkspaceError("workspace must be an absolute path")
        local = Path(text).expanduser()
        value = str(local.resolve()) if local.exists() else text
        return str(WorkspaceService(self.cfg).resolve(value))

    def _prompt(self, request_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        with self._lock:
            session = self._sessions.get(session_id)
            if session is not None and session.busy:
                self._error(request_id, -32600, "a run is already active in this session")
                return
        if session is None:
            self._error(request_id, -32602, "unknown session")
            return
        text = _join_prompt(params.get("prompt"))
        if not text.strip():
            self._error(request_id, -32602, "the prompt is empty")
            return
        with self._lock:
            if session.busy:
                self._error(request_id, -32600, "a run is already active in this session")
                return
            session.busy = True
            session.cancel_requested = False
            worker = threading.Thread(
                target=self._prompt_worker,
                args=(session, request_id, text.strip()),
                name=f"acp-{session.acp_id}",
                daemon=True,
            )
            self._workers.add(worker)
        worker.start()

    # -- one run -----------------------------------------------------------
    def _prompt_worker(self, session: _Session, request_id: Any, text: str) -> None:
        stop_reason = "end_turn"
        try:
            if self._closing:
                stop_reason = "cancelled"
                return
            try:
                started = self._start_run(session, text)
            except WorkbenchError as exc:
                self._chunk(session, str(exc))
                stop_reason = "refusal"
                return
            except Exception as exc:  # noqa: BLE001 - a crash is a refusal the client can read
                self._chunk(session, f"{type(exc).__name__}: {exc}")
                stop_reason = "refusal"
                return
            if started.get("session_id"):
                session.faraday_session_id = str(started["session_id"])
            run_id = str(started.get("run_id") or "")
            session.run_id = run_id
            row = started.get("run") or {}
            if row.get("status") not in (None, "running"):
                reason = str(row.get("reason") or "the run was refused")
                self._chunk(session, reason)
                stop_reason = "refusal"
                return
            if self._closing or session.cancel_requested:
                with contextlib.suppress(WorkbenchError):
                    self.runtime.cancel(run_id)
            stop_reason = self._drive(session, run_id)
        finally:
            # Free the session first: a client may prompt again the moment it is answered.
            with self._lock:
                session.busy = False
                session.run_id = ""
                session.cancel_requested = False
            self._respond(request_id, {"stopReason": stop_reason})
            with self._lock:
                self._workers.discard(threading.current_thread())

    def _start_run(self, session: _Session, text: str) -> dict[str, Any]:
        request = RunRequest(
            text,
            session.workspace,
            mode="build",
            perms="manual",
            session_id=session.faraday_session_id,
        )
        deadline = time.monotonic() + BUSY_WAIT_S
        while True:
            try:
                return self.runtime.start(request)
            except WorkbenchError as exc:
                waiting = exc.code in ("workspace_busy", "gpu_busy") and time.monotonic() < deadline
                if not waiting or self._closing or session.cancel_requested:
                    raise
            time.sleep(0.05)

    def _pump_events(
        self,
        session: _Session,
        run_id: str,
        last_seq: int,
        terminal: dict[str, Any] | None,
        sent_delta: bool,
    ) -> tuple[int, dict[str, Any] | None, bool]:
        try:
            events = self.runtime.events(run_id, last_seq).get("events") or []
        except WorkbenchError:
            events = []
        for event in events:
            last_seq = max(last_seq, int(event.get("seq") or 0))
            kind = event.get("kind")
            data = event.get("data") or {}
            if kind == "run.delta":
                text = str(data.get("text") or "")
                if text:
                    sent_delta = True
                    self._chunk(session, text)
            elif kind == "run.tool":
                self._tool_update(session, event)
            elif kind in ("run.done", "run.failed", "run.cancelled"):
                terminal = data
        return last_seq, terminal, sent_delta

    def _drive(self, session: _Session, run_id: str) -> str:
        last_seq = 0
        terminal: dict[str, Any] | None = None
        sent_delta = False
        asked: set[str] = set()
        payload: dict[str, Any] = {}
        while True:
            last_seq, terminal, sent_delta = self._pump_events(
                session, run_id, last_seq, terminal, sent_delta
            )
            payload = self.runtime.inspect(run_id)
            status = str(payload["run"]["status"])
            if status in TERMINAL:
                break
            for approval in payload.get("approvals") or []:
                if approval.get("status") != "pending":
                    continue
                approval_id = str(approval.get("id") or "")
                if not approval_id or approval_id in asked:
                    continue
                asked.add(approval_id)
                self._handle_permission(session, run_id, approval)
            time.sleep(0.05)
        last_seq, terminal, sent_delta = self._pump_events(
            session, run_id, last_seq, terminal, sent_delta
        )
        row = payload.get("run") or {}
        terminal = terminal or {}
        if status == "succeeded":
            final_text = str(terminal.get("text") or "")
            if final_text and not sent_delta:
                self._chunk(session, final_text)
            return "end_turn"
        if status == "cancelled":
            return "cancelled"
        reason = str(terminal.get("reason") or row.get("reason") or "")
        if reason:
            self._chunk(session, reason)
        return "end_turn"

    def _tool_update(self, session: _Session, event: dict[str, Any]) -> None:
        data = event.get("data") or {}
        name = str(data.get("tool") or "tool")
        target = str(data.get("target") or "")
        result = data.get("result") if isinstance(data.get("result"), dict) else {}
        text = str(result.get("output") or result.get("error") or "")
        if len(text) > TOOL_TEXT_LIMIT:
            text = text[:TOOL_TEXT_LIMIT]
        title = f"{name}: {target}" if target else name
        self._notify(
            "session/update",
            {
                "sessionId": session.acp_id,
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": f"tool-{event.get('seq')}",
                    "title": title,
                    "kind": _tool_kind(name, str(data.get("kind") or "")),
                    "status": "completed" if result.get("ok") else "failed",
                    "content": [
                        {"type": "content", "content": {"type": "text", "text": text}}
                    ],
                },
            },
        )

    # -- approvals ---------------------------------------------------------
    def _handle_permission(
        self, session: _Session, run_id: str, approval: dict[str, Any]
    ) -> None:
        params = self._permission_params(session, approval)
        request_id = next(self._ids)
        waiter: dict[str, Any] = {"event": threading.Event(), "message": None}
        with self._lock:
            self._waiters[request_id] = waiter
        self._send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "session/request_permission",
                "params": params,
            }
        )
        reply = self._wait_for_client(
            request_id, waiter, session, run_id, str(approval.get("id") or "")
        )
        self._apply_permission(session, run_id, approval, reply)

    def _wait_for_client(
        self,
        request_id: int,
        waiter: dict[str, Any],
        session: _Session,
        run_id: str,
        approval_id: str,
    ) -> dict[str, Any] | None:
        try:
            while True:
                if waiter["event"].wait(0.05):
                    return waiter["message"]
                if session.cancel_requested or self._closing:
                    return None
                try:
                    payload = self.runtime.inspect(run_id)
                except WorkbenchError:
                    return None
                if str(payload["run"]["status"]) in TERMINAL:
                    return None
                row = next(
                    (
                        item
                        for item in payload.get("approvals") or []
                        if str(item.get("id") or "") == approval_id
                    ),
                    None,
                )
                if row is None or row.get("status") != "pending":
                    return None
        finally:
            with self._lock:
                self._waiters.pop(request_id, None)

    def _permission_params(
        self, session: _Session, approval: dict[str, Any]
    ) -> dict[str, Any]:
        kind = str(approval.get("kind") or "")
        tool = str(approval.get("tool") or "")
        target = str(approval.get("target") or "")
        if kind == "question":
            arguments = approval.get("arguments")
            arguments = arguments if isinstance(arguments, dict) else {}
            choices = [
                str(choice).strip()
                for choice in (arguments.get("choices") or [])
                if str(choice).strip()
            ]
            options = [
                {
                    "optionId": f"choice-{index}",
                    "name": choice,
                    "kind": "allow_once",
                }
                for index, choice in enumerate(choices)
            ]
            options.append(
                {
                    "optionId": "reject",
                    "name": "Let Faraday decide",
                    "kind": "reject_once",
                }
            )
            title = target or "Question"
            tool_kind = "other"
            text = target
        else:
            options = [
                {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                {"optionId": "reject", "name": "Not now", "kind": "reject_once"},
            ]
            title = f"{tool}: {target}" if target else (tool or "Tool")
            tool_kind = _tool_kind(tool, kind)
            text = _permission_text(approval, target or f"{tool} needs your approval")
        return {
            "sessionId": session.acp_id,
            "toolCall": {
                "toolCallId": str(approval.get("id") or ""),
                "title": title,
                "kind": tool_kind,
                "status": "pending",
                "content": [
                    {"type": "content", "content": {"type": "text", "text": text}}
                ],
            },
            "options": options,
        }

    def _apply_permission(
        self,
        session: _Session,
        run_id: str,
        approval: dict[str, Any],
        reply: dict[str, Any] | None,
    ) -> None:
        option = ""
        if reply is not None and "error" not in reply:
            result = reply.get("result")
            outcome = result.get("outcome") if isinstance(result, dict) else None
            if isinstance(outcome, dict) and outcome.get("outcome") == "selected":
                option = str(outcome.get("optionId") or "")
        if str(approval.get("kind") or "") == "question":
            arguments = approval.get("arguments")
            arguments = arguments if isinstance(arguments, dict) else {}
            choices = [
                str(choice).strip()
                for choice in (arguments.get("choices") or [])
                if str(choice).strip()
            ]
            if option.startswith("choice-"):
                with contextlib.suppress(ValueError):
                    index = int(option.split("-", 1)[1])
                    if 0 <= index < len(choices):
                        if self._safe(self.runtime.answer, run_id, approval.get("id"), choices[index]):
                            return
                        # A refused answer must still release the run that waits for it.
            self._safe(self.runtime.approve, run_id, approval.get("id"), "skip")
            return
        if option == "allow":
            self._safe(self.runtime.approve, run_id, approval.get("id"), True)
        else:
            self._safe(self.runtime.approve, run_id, approval.get("id"), "skip")

    @staticmethod
    def _safe(function: Any, *args: Any) -> bool:
        with contextlib.suppress(WorkbenchError, OSError, ValueError):
            function(*args)
            return True
        return False

    def _cancel_notification(self, message: dict[str, Any]) -> None:
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        session_id = str(params.get("sessionId") or "")
        with self._lock:
            session = self._sessions.get(session_id)
        if session is None:
            return
        session.cancel_requested = True
        run_id = session.run_id
        if run_id:
            with contextlib.suppress(WorkbenchError):
                self.runtime.cancel(run_id)

    def _shutdown(self) -> None:
        self._closing = True
        with self._lock:
            sessions = list(self._sessions.values())
        for session in sessions:
            session.cancel_requested = True
            if session.run_id:
                with contextlib.suppress(WorkbenchError):
                    self.runtime.cancel(session.run_id)
        with self._lock:
            workers = list(self._workers)
        for worker in workers:
            worker.join(timeout=5)


def _permission_text(approval: dict[str, Any], target: str) -> str:
    """Everything the owner's own screen shows before an approval."""
    parts = [target]
    warnings = []
    if approval.get("network"):
        sites = [str(site) for site in approval.get("sites") or []]
        warnings.append(f"uses the network, only {', '.join(sites)}" if sites else "uses the network")
    warnings += [f"uses {key}" for key in approval.get("keys") or []]
    if approval.get("kind") == "shell" and (
        approval.get("sandbox") == "off" or approval.get("sandbox_note")
    ):
        warnings.append("no sandbox")
    if warnings:
        parts.insert(0, f"[{', '.join(warnings)}]")
    parts.extend(str(approval.get(key) or "") for key in ("reason", "sandbox_note"))
    command = " ".join(str(part) for part in approval.get("command") or [])
    if command and command != target:
        parts.append(command)
    if approval.get("diff"):
        parts.append(str(approval["diff"]))
    elif approval.get("arguments"):
        parts.append(json.dumps(approval["arguments"], indent=2, default=str))
    text = "\n".join(part for part in parts if part)
    if len(text) > PERMISSION_TEXT_LIMIT:
        text = text[:PERMISSION_TEXT_LIMIT] + "\n[cut: the full change is in Faraday]"
    return text


def _join_prompt(prompt: Any) -> str:
    if not isinstance(prompt, list):
        return ""
    parts: list[str] = []
    for block in prompt:
        if not isinstance(block, dict):
            continue
        kind = str(block.get("type") or "")
        if kind == "text":
            text = str(block.get("text") or "")
            if text:
                parts.append(text)
        elif kind == "resource":
            resource = block.get("resource")
            resource = resource if isinstance(resource, dict) else block
            uri = str(resource.get("uri") or block.get("uri") or "")
            text = str(resource.get("text") or block.get("text") or "")
            if text:
                parts.append(f"{uri}\n{text}" if uri else text)
    return "\n".join(parts)


def serve(
    cfg: dict[str, Any],
    *,
    stdin: TextIO,
    stdout: TextIO,
    runtime: AgentRuntime | None = None,
    model_factory: Any = None,
    store_path: Any = None,
) -> int:
    """Serve one ACP connection until stdin reaches EOF; return the exit code."""
    return _Server(
        cfg,
        stdin=stdin,
        stdout=stdout,
        runtime=runtime,
        model_factory=model_factory,
        store_path=store_path,
    ).serve()

"""Owner chat over the local control service.

The browser has already passed the owner login and the Node same-origin/role
checks. This module owns the session state, refuses ``yolo`` regardless of what
the browser asks for, and turns an ``ask`` policy decision into a separate
approval request instead of silently running it.
"""
from __future__ import annotations

import secrets
import shlex
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .. import config as config_mod
from .. import costing, repl
from .. import session as session_mod

MAX_MESSAGE_CHARS = 8000
ALLOWED_PERMS = ("smart", "manual", "full_access")


class ChatError(RuntimeError):
    """A request the control API can answer with a clear status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class PendingApproval:
    id: str
    session_id: str
    line: str
    action: str
    reason: str
    rule: str
    created: float
    expires: float


@dataclass
class PreparedChat:
    """A validated turn that holds its session lock until it is answered."""

    state: repl.ReplState
    message: str
    _release: Callable[[], None]
    approval: dict[str, Any] | None = None
    _released: bool = False

    def close(self) -> None:
        if self._released:
            return
        self._released = True
        self._release()


class ChatManager:
    """A small, bounded set of browser chat sessions.

    Sessions are also persisted by ``repl.handle``; the in-memory map only keeps
    the live budget and approval state. Loading an old session from disk is
    therefore possible after a control-service restart.
    """

    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        handler: Callable[..., dict[str, Any]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        max_sessions: int | None = None,
        approval_timeout_s: float | None = None,
    ) -> None:
        control = cfg.get("control") if isinstance(cfg.get("control"), dict) else {}
        self.cfg = cfg
        self._handler = handler or repl.handle
        self._clock = clock
        self.max_sessions = max(
            1, int(max_sessions if max_sessions is not None else control.get("max_chat_sessions", 3))
        )
        self.approval_timeout_s = max(
            5.0,
            float(
                approval_timeout_s
                if approval_timeout_s is not None
                else control.get("chat_approval_timeout_s", 120)
            ),
        )
        self._states: OrderedDict[str, repl.ReplState] = OrderedDict()
        self._locks: dict[str, threading.RLock] = {}
        self._active: dict[str, int] = {}
        self._approvals: dict[str, PendingApproval] = {}
        self._lock = threading.RLock()

    # -- public API -----------------------------------------------------
    def prepare(self, body: dict[str, Any]) -> PreparedChat:
        """Validate a turn without running it.

        Streaming responses need the same validation before the response headers
        are sent, so a refused permission or an oversized message is still an
        HTTP 400/413 rather than a 200 stream containing an error event.
        """
        message = str(body.get("message") or "").strip()
        if not message:
            raise ChatError(400, "message is required")
        if len(message) > MAX_MESSAGE_CHARS:
            raise ChatError(413, f"message is longer than {MAX_MESSAGE_CHARS} characters")

        mode = self._mode(body.get("mode"))
        perms = self._perms(body.get("perms"))
        self._refuse_yolo_command(message)
        session_id = str(body.get("session_id") or "").strip()
        state, lock = self._reserve_state(
            session_id, mode=mode, perms=perms
        )
        try:
            # Hold the per-session lock from validation through the run. Two
            # tabs on the same session must not change one another's policy
            # while a turn is in flight.
            lock.acquire()
            if mode is not None:
                state.session.mode = mode
            if perms is not None:
                state.session.perms = perms
            approval = self._approval_for(state, message)
            return PreparedChat(
                state=state,
                message=message,
                _release=lambda: self._release_state(state.session_id, lock),
                approval=approval,
            )
        except Exception:
            self._release_state(state.session_id, lock)
            raise

    def handle(self, body: dict[str, Any]) -> dict[str, Any]:
        prepared = self.prepare(body)
        try:
            if prepared.approval is not None:
                return self._approval_payload(prepared)
            return self._run(prepared.state, prepared.message, approve=None)
        finally:
            prepared.close()

    def stream(
        self,
        prepared: PreparedChat,
        emit: Callable[[dict[str, Any]], None],
    ) -> dict[str, Any] | None:
        """Run a prepared turn, emitting NDJSON events as provider text arrives.

        An approval is one event, because nothing runs until the owner approves
        it through the separate JSON route. A normal turn emits `start`, zero or
        more `delta` events, and the caller emits its `final` payload.
        """
        try:
            if prepared.approval is not None:
                emit({"type": "approval", **self._approval_payload(prepared)})
                return None
            state = prepared.state
            emit(
                {
                    "type": "start",
                    "session_id": state.session_id,
                    "mode": state.session.mode,
                    "perms": state.session.perms,
                }
            )

            def on_delta(text: str) -> None:
                chunk = str(text or "")
                if chunk:
                    emit({"type": "delta", "text": chunk})

            return self._run(
                state,
                prepared.message,
                approve=None,
                on_delta=on_delta,
            )
        finally:
            prepared.close()

    def _approval_payload(self, prepared: PreparedChat) -> dict[str, Any]:
        state = prepared.state
        return {
            "ok": False,
            "approval_required": True,
            "approval": prepared.approval,
            "session_id": state.session_id,
            "mode": state.session.mode,
            "perms": state.session.perms,
        }

    def approve(self, body: dict[str, Any]) -> dict[str, Any]:
        approval_id = str(body.get("approval_id") or "").strip()
        with self._lock:
            pending = self._approvals.pop(approval_id, None)
        if pending is None:
            raise ChatError(404, "approval not found or already used")
        if self._clock() > pending.expires:
            raise ChatError(410, "approval expired; ask again")
        state = self._states.get(pending.session_id)
        if state is None:
            raise ChatError(409, "the chat session is no longer live; ask again")

        if body.get("approved") is not True:
            return {
                "ok": True,
                "approved": False,
                "output": "Approval declined; nothing ran.",
                "session_id": state.session_id,
                "mode": state.session.mode,
                "perms": state.session.perms,
            }

        # The handler checks the policy again. The callback is the only way an
        # ask becomes a yes, and it is only reachable from this explicit route.
        return self._run(state, pending.line, approve=lambda _decision, _action: True)

    # -- validation -----------------------------------------------------
    def _mode(self, value: Any) -> str | None:
        if value is None or str(value).strip() == "":
            return None
        try:
            return session_mod.normalize_mode(str(value))
        except session_mod.SessionError as exc:
            raise ChatError(400, str(exc)) from exc

    def _perms(self, value: Any) -> str | None:
        if value is None or str(value).strip() == "":
            return None
        text = str(value).strip().lower()
        if text in ("yolo", "yes", "danger"):
            raise ChatError(400, "yolo is refused by the control service; use smart, manual, or full_access")
        if text in ("full-access", "full access"):
            text = "full_access"
        if text not in ALLOWED_PERMS and text not in ("auto", "ask"):
            raise ChatError(400, "permissions must be smart, manual, or full_access")
        return session_mod.normalize_perms(text)

    def _refuse_yolo_command(self, message: str) -> None:
        """`/perms yolo` is a session change, but the web surface still refuses it."""
        if not message.startswith("/"):
            return
        try:
            parts = shlex.split(message)
        except ValueError:
            return
        if (
            parts
            and parts[0].lower() == "/perms"
            and len(parts) > 1
            and parts[1].lower() in ("yolo", "yes", "danger")
        ):
            raise ChatError(400, "yolo is refused by the control service; use smart or manual")

    def _reserve_state(
        self, session_id: str, *, mode: str | None, perms: str | None
    ) -> tuple[repl.ReplState, threading.RLock]:
        """Return a state and its lock, and mark the state as active.

        The active count prevents the bounded-state eviction from removing a
        session that is between ``prepare`` and its run.
        """
        with self._lock:
            state = self._states.get(session_id) if session_id else None
            if state is None:
                if session_id:
                    try:
                        state = repl.load_state(
                            self.cfg,
                            session_id,
                            cwd=str(config_mod.REPO_ROOT),
                        )
                    except session_mod.SessionError as exc:
                        raise ChatError(400, str(exc)) from exc
                    # A terminal session may have been saved with yolo. The
                    # browser surface never inherits that permission.
                    if state.session.perms == "yolo":
                        state.session.perms = "manual"
                else:
                    state = repl.ReplState(
                        cfg=self.cfg,
                        cwd=str(config_mod.REPO_ROOT),
                        session=session_mod.Session(
                            mode=mode or "build",
                            perms=perms or "smart",
                        ),
                    )
                self._states[state.session_id] = state
            self._states.move_to_end(state.session_id)
            lock = self._locks.setdefault(state.session_id, threading.RLock())
            self._active[state.session_id] = self._active.get(state.session_id, 0) + 1
            while len(self._states) > self.max_sessions:
                victim = next(
                    (
                        candidate
                        for candidate in self._states
                        if self._active.get(candidate, 0) == 0
                    ),
                    None,
                )
                if victim is None:
                    break
                self._states.pop(victim, None)
                self._locks.pop(victim, None)
                self._active.pop(victim, None)
                for approval_id, pending in list(self._approvals.items()):
                    if pending.session_id == victim:
                        self._approvals.pop(approval_id, None)
            return state, lock

    def _release_state(self, session_id: str, lock: threading.RLock) -> None:
        released = False
        try:
            lock.release()
            released = True
        finally:
            if released:
                with self._lock:
                    remaining = self._active.get(session_id, 1) - 1
                    if remaining > 0:
                        self._active[session_id] = remaining
                    else:
                        self._active.pop(session_id, None)

    # -- execution ------------------------------------------------------
    def _approval_for(self, state: repl.ReplState, line: str) -> dict[str, Any] | None:
        if not line.startswith("/"):
            return None
        try:
            parts = shlex.split(line)
        except ValueError:
            return None
        if not parts:
            return None
        command, args = parts[0].lower(), parts[1:]
        policy = repl.command_policy(state, command, args)
        if policy is None:
            return None
        kind, target = policy
        decision = state.session.check(kind, target)
        if not decision.ask:
            return None

        approval_id = secrets.token_urlsafe(12)
        now = self._clock()
        expires = now + self.approval_timeout_s
        with self._lock:
            for old_id, pending in list(self._approvals.items()):
                if pending.session_id == state.session_id:
                    self._approvals.pop(old_id, None)
            self._approvals[approval_id] = PendingApproval(
                id=approval_id,
                session_id=state.session_id,
                line=line,
                action=command,
                reason=decision.reason,
                rule=decision.rule,
                created=now,
                expires=expires,
            )
        return {
            "id": approval_id,
            "action": command,
            "reason": decision.reason,
            "rule": decision.rule,
            "expires_at": (datetime.now(UTC) + timedelta(seconds=self.approval_timeout_s)).isoformat(),
        }

    def _run(
        self,
        state: repl.ReplState,
        line: str,
        *,
        approve: Callable[[Any, str], bool] | None,
        on_delta: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            lock = self._locks.setdefault(state.session_id, threading.RLock())
        try:
            with lock:
                if on_delta is None:
                    result = self._handler(state, line, approve=approve)
                else:
                    result = self._handler(
                        state, line, approve=approve, on_delta=on_delta
                    )
        except ChatError:
            raise
        except Exception as exc:
            raise ChatError(500, f"chat turn failed: {type(exc).__name__}: {exc}") from exc
        if state.session.perms == "yolo":
            state.session.perms = "manual"
        return self._payload(state, result)

    def _payload(self, state: repl.ReplState, result: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": bool(result.get("ok")),
            "output": str(result.get("output") or ""),
            "session_id": state.session_id,
            "mode": state.session.mode,
            "perms": state.session.perms,
            "policy": result.get("policy"),
            "hooks": [str(item) for item in (result.get("hooks") or [])],
            "usage": costing.summary(state.usage, state.cfg),
            "transcript": [
                {"role": message.get("role"), "content": str(message.get("content") or "")[:8000]}
                for message in state.transcript[-40:]
                if message.get("role") in ("user", "assistant")
            ],
            "at": datetime.now(UTC).isoformat(),
        }
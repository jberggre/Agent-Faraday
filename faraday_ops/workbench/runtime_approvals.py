"""Approval and ask-the-owner methods for the workbench runtime, moved out of runtime.py.

This is a move, not a rewrite: every method keeps its name and its exact body.
The mixin is listed as a base class of AgentRuntime, so the methods bind to the
same instance attributes they always did.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from .. import sprint as sprint_mod
from ..safety.approvals import canonical_action_digest
from ..safety.protected_paths import redact_secret_read
from . import egress_run
from . import planned as planned_mod
from .runtime_common import _bounded_json
from .store import StoreError, _now
from .tools import ToolPreview, ToolResult

MAX_QUESTIONS = 5  # questions one run may put to the owner

if TYPE_CHECKING:
    from .runtime import _Control


class _ApprovalsMixin:
    def _approval_wait(self, control: _Control, kind: str) -> tuple[float, bool]:
        """How long to wait for an answer, and whether the run is waiting for its owner rather than timing out.

        Only a run the owner started in the App waits long; a screen approval keeps its two minutes, and every
        other run (driver, headless, chat) keeps the short limit.
        """
        if kind == "screen":
            return min(self.approval_timeout_s, 120.0), False
        if control.front:
            return self.owner_wait_s, True
        return self.approval_timeout_s, False

    @staticmethod
    def _waiting_note(seconds: float) -> str:
        if seconds >= 5400:
            span = f"{seconds / 3600:g} hours"
        elif seconds >= 90:
            span = f"{seconds / 60:.0f} minutes"
        else:
            span = f"{seconds:.0f} seconds"
        return (
            "Faraday is paused here and has let go of the graphics card. It does nothing until you "
            f"answer, and will wait up to {span}."
        )

    def _waiting_for_owner(self, control: _Control, kind: str, call: Callable[[], Any], cancelled: Any) -> Any:
        """Run one wait for the owner. A waiting run gives the GPU up, and the wait is not its run time."""
        if not self._approval_wait(control, kind)[1]:
            return call()
        gave = bool(control.lease_token)
        monitor = control.monitor
        if gave:
            token = control.lease_token
            control.lease_token = ""
            if monitor is not None:
                monitor.hold = True
            self._release_lease(token)
        began = time.monotonic()
        try:
            result = call()
            if gave and not control.cancel.is_set() and not control.finished:
                self._take_gpu_back(control, began)
            if control.cancel.is_set() and not control.finished:
                self._finish(control, "cancelled", control.cancel_reason)
                return cancelled
            return result
        finally:
            if gave and monitor is not None:
                monitor.hold = False
            waited = time.monotonic() - began
            control.waited_s += waited
            control.started += waited

    def _take_gpu_back(self, control: _Control, began: float) -> None:
        """After an answer: the card again, but not while another run the owner started has it."""
        announced = False
        while not control.cancel.is_set():
            if not sprint_mod.front_held(self._gpu_lease_path, ""):
                try:
                    lease = sprint_mod.acquire(
                        self._gpu_lease_path, sprint_mod.INTERACTIVE, pid=os.getpid(),
                        ttl_s=max(300.0, control.runtime_s + self.approval_timeout_s + 60.0),
                        interactive=True, front=True,
                    )
                except OSError:
                    lease = {}
                if lease.get("ok") and lease.get("token"):
                    with self._lock:
                        if not self._gpu_token:
                            self._gpu_token = str(lease["token"])
                    control.lease_token = str(lease["token"])
                    with contextlib.suppress(StoreError):
                        waited = control.waited_s + time.monotonic() - began
                        self.bus.publish(control.run_id, "run.resumed", {"waited_s": round(waited, 1)})
                    return
            if not announced:
                announced = True
                with contextlib.suppress(StoreError):
                    self.bus.publish(control.run_id, "run.paused", {"reason": "another run of yours has the graphics card"})
            control.cancel.wait(0.25)

    @staticmethod
    def _proposed_action(
        control: _Control,
        name: str,
        args: dict[str, Any],
        preview: ToolPreview,
        approval_kind: str,
    ) -> dict[str, Any]:
        command: Any = list(preview.command) if preview.command else args.get("command") or ""
        content = args.get("content")
        if content is None:
            content = args.get("text")
        if content is None:
            content = preview.diff[:16_000] if preview.diff else ""
        if not content and args:
            content = json.dumps(_bounded_json(args), sort_keys=True, default=str)
        resolution = getattr(control, "resolution", None)
        chat_spec = getattr(resolution, "chat_spec", None) if resolution is not None else None
        provider = str(
            args.get("provider")
            or (chat_spec.get("provider") if isinstance(chat_spec, dict) else "")
            or ""
        )
        return {
            "action_kind": str(approval_kind or preview.action or "").strip().lower(),
            "summary": str(preview.reason or preview.target or name),
            "content": str(content or ""),
            "command": command,
            "cwd": str(args.get("cwd") or getattr(control, "workspace", "") or ""),
            "destination": str(
                args.get("destination") or args.get("url") or args.get("to") or preview.target or ""
            ),
            "provider": provider,
        }

    @staticmethod
    def _proposal(name: str, args: dict[str, Any], preview: ToolPreview) -> dict[str, Any]:
        return {
            "tool": name,
            "target": preview.target,
            "diff": preview.diff[:200_000],
            "arguments": _bounded_json(args, 200_000),
        }

    def _keep_proposal(self, approval_id: str, name: str, args: dict[str, Any], preview: ToolPreview) -> None:
        """An approval that ran out keeps what was proposed, in full, in the run's record."""
        proposed = self._proposal(name, args, preview)
        with self.store.transaction() as connection:
            row = connection.execute("SELECT payload FROM approvals WHERE id = ?", (approval_id,)).fetchone()
            if row is None:
                return
            try:
                payload = json.loads(row["payload"] or "{}")
            except (TypeError, ValueError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            payload["proposed"] = proposed
            connection.execute(
                "UPDATE approvals SET payload = ? WHERE id = ?", (json.dumps(payload, default=str), approval_id)
            )

    def _ask_owner(
        self, control: _Control, name: str, args: dict[str, Any], preview: ToolPreview
    ) -> ToolResult | None:
        return self._waiting_for_owner(
            control, "question", lambda: self._ask_owner_now(control, name, args, preview), None
        )

    def _ask_owner_now(
        self, control: _Control, name: str, args: dict[str, Any], preview: ToolPreview
    ) -> ToolResult | None:
        """Put one question to the owner and wait; silence never ends the run."""
        question = str(args.get("question") or "").strip()[:1000]
        raw = args.get("choices")
        choices = [str(c).strip()[:200] for c in raw if str(c).strip()][:6] if isinstance(raw, list) else []

        def done(result: ToolResult) -> ToolResult:
            self._tool_hook(control, "post_tool", name, args, result)
            self._publish_tool(control, name, args, result, preview)
            return result

        if not question:
            return done(ToolResult(False, error="question is required"))
        if control.questions >= MAX_QUESTIONS:
            return done(
                ToolResult(
                    False,
                    error="no more questions in this run: choose the safest option, say which "
                    "you chose, and continue.",
                )
            )
        control.questions += 1
        approval_id = f"ap-{secrets.token_hex(8)}"
        runtime_left = control.started + (control.runtime_s or self.runtime_s) - time.monotonic()
        timeout, waiting = self._approval_wait(control, "question")
        if not waiting:
            timeout = max(0.0, min(timeout, runtime_left))
        expires = (datetime.now(UTC) + timedelta(seconds=timeout)).isoformat()
        arguments = {"question": question, "choices": choices}
        waits = {"waiting": True, "waiting_note": self._waiting_note(timeout)} if waiting else {}
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO approvals (id, run_id, kind, target, payload, status, created_at, expires_at) VALUES (?, ?, 'question', ?, ?, 'pending', ?, ?)",
                (
                    approval_id,
                    control.run_id,
                    question,
                    json.dumps({"tool": name, "arguments": arguments, **waits}),
                    _now(),
                    expires,
                ),
            )
        with self._lock:
            control.approval_id = approval_id
            control.approval_decision = None
            control.answer_text = ""
            control.approval_event.clear()
        self._set_status(control.run_id, "awaiting_approval")
        self._mood(control, "listening")
        self.bus.publish(
            control.run_id,
            "run.approval",
            {
                "approval_id": approval_id,
                "tool": name,
                "kind": "question",
                "target": question,
                "arguments": arguments,
                "expires_at": expires,
                **waits,
            },
        )
        deadline = time.monotonic() + timeout
        while not control.approval_event.wait(0.1):
            if control.budget_blocked or control.cancel.is_set() or time.monotonic() >= deadline:
                break
        with self._lock:
            decision, said = control.approval_decision, control.answer_text
            control.approval_decision = None
            control.approval_id = ""
        if control.budget_blocked:
            self._set_approval(approval_id, "cancelled")
            self._finish(control, "failed", control.budget_blocked)
            return None
        if control.cancel.is_set():
            self._set_approval(approval_id, "cancelled")
            self._finish(control, "cancelled", control.cancel_reason)
            return None
        if decision is False:
            self._finish(control, "cancelled", "you stopped it at a question")
            return None
        if decision is None:
            self._set_approval(approval_id, "expired")
            self.bus.publish(
                control.run_id, "run.approval", {"approval_id": approval_id, "status": "expired"}
            )
        self._set_status(control.run_id, "running")
        if decision == "answered":
            return done(ToolResult(True, output=f"The owner answered: {said}"))
        return done(
            ToolResult(
                False,
                error="the owner did not answer. Choose the safest option, say which you chose, "
                "and continue. Do not ask the same thing again.",
            )
        )

    def _site_limits(self, name: str, args: dict[str, Any], sandbox: str) -> dict[str, Any]:
        """The only sites a networked command would reach, and which of them the owner has not listed."""
        if sandbox == "off":
            return {}
        try:
            found = egress_run.for_call(self.cfg, name, args)
        except ValueError:
            return {}
        if found is None:
            return {}
        keys = {"keys": [key.words() for key in found.keys]} if found.keys else {}
        return {"sites": [*found.new, *found.listed], "sites_new": list(found.new), **keys}

    def _request_approval(
        self,
        control: _Control,
        name: str,
        args: dict[str, Any],
        preview: ToolPreview,
        sandbox: str = "off",
        *,
        kind: str | None = None,
        screen_preview: dict[str, Any] | None = None,
    ) -> str:
        return self._waiting_for_owner(
            control,
            kind or preview.action,
            lambda: self._request_approval_now(
                control, name, args, preview, sandbox, kind=kind, screen_preview=screen_preview
            ),
            "cancelled",
        )

    def _request_approval_now(
        self,
        control: _Control,
        name: str,
        args: dict[str, Any],
        preview: ToolPreview,
        sandbox: str = "off",
        *,
        kind: str | None = None,
        screen_preview: dict[str, Any] | None = None,
    ) -> str:
        approval_kind = kind or preview.action
        approval_id = f"ap-{secrets.token_hex(8)}"
        timeout, waiting = self._approval_wait(control, approval_kind)
        waits = {"waiting": True, "waiting_note": self._waiting_note(timeout)} if waiting else {}
        expires = datetime.now(UTC) + timedelta(seconds=timeout)
        preview_payload = {**preview.as_dict(), "diff": preview.diff[:16_000]}
        # The owner (and any automated approver) must see that this call
        # leaves the sandbox's empty network namespace, and whether it runs
        # in a sandbox at all.
        network = preview.action == "network" or (
            name in ("shell_run", "proc_start") and bool(args.get("network"))
        )
        if approval_kind == "screen":
            from . import screen_tools

            arguments = {
                key: screen_tools.clean_screen_text(value, limit=4000)
                for key, value in args.items()
                if key in {"window", "text", "why", "combo"}
            }
            if "control" in args:
                arguments["control"] = args["control"]
        else:
            arguments = _bounded_json(args)
        proposed_action = self._proposed_action(control, name, args, preview, approval_kind)
        action_digest = canonical_action_digest(proposed_action)
        payload = {
            "tool": name,
            "arguments": arguments,
            "preview": preview_payload,
            "network": network,
            "sandbox": sandbox,
            "sandbox_note": control.sandbox_note,
            "action_digest": action_digest,
            "proposed_action": proposed_action,
            **self._site_limits(name, args, sandbox),
            **waits,
            # A long wait can end in a restart: what was proposed is on the record from the start.
            **({"proposed": self._proposal(name, args, preview)} if waiting else {}),
        }
        if approval_kind == "screen" and screen_preview is not None:
            payload["screen"] = {
                "whole_window": bool(screen_preview.get("whole_window")),
                "text_so_far": str(screen_preview.get("text_so_far") or "")[:12_000],
                "screen_text": str(screen_preview.get("screen_text") or "")[:12_000],
            }
        # The owner approved this request with the plan or for the rest of this turn,
        # so it is recorded and goes ahead without stopping. Anything else still asks.
        planned_ok = planned_mod.covers(
            getattr(control, "planned", frozenset()), approval_kind, preview.target, network=network, tool=name
        )
        run_ok = (
            not network
            and approval_kind in getattr(control, "grant_run_kinds", ())
            and name in planned_mod.covered_tools(approval_kind)
        )
        trusted = planned_ok or run_ok
        auto_reason = "in the plan you approved" if planned_ok else "allowed for the rest of this turn"
        if trusted:
            payload["auto"] = True
            payload["auto_reason"] = auto_reason
        status = "approved" if trusted else "pending"
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO approvals (id, run_id, kind, target, payload, status, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    approval_id,
                    control.run_id,
                    approval_kind,
                    preview.target,
                    json.dumps(payload, default=str),
                    status,
                    _now(),
                    expires.isoformat(),
                ),
            )
        if trusted:
            control.last_approval_id = approval_id
            self._set_status(control.run_id, "running")
            self.bus.publish(
                control.run_id,
                "run.approval",
                {
                    "approval_id": approval_id,
                    "status": "approved",
                    "tool": name,
                    "kind": approval_kind,
                    "target": preview.target,
                    "action_digest": action_digest,
                    "auto": True,
                    "auto_reason": auto_reason,
                    "reason": auto_reason,
                },
            )
            return "approved"
        if approval_kind == "screen" and screen_preview is not None:
            control.screen_approval_paths[approval_id] = str(
                screen_preview.get("picture_path") or ""
            )
        with self._lock:
            control.approval_id = approval_id
            control.approval_decision = None
            control.approval_event.clear()
        self._set_status(control.run_id, "awaiting_approval")
        self._mood(control, "listening")
        self.bus.publish(
            control.run_id,
            "run.approval",
            {
                "approval_id": approval_id,
                "tool": name,
                "kind": approval_kind,
                "target": preview.target,
                "diff": preview.diff[:16_000],
                "command": list(preview.command),
                "expires_at": expires.isoformat(),
                "arguments": arguments,
                "reason": preview.reason,
                "network": network,
                "sandbox": sandbox,
                "sandbox_note": control.sandbox_note,
                "action_digest": action_digest,
                **self._site_limits(name, args, sandbox),
                **waits,
                **(
                    {
                        "whole_window": bool(screen_preview.get("whole_window")),
                        "text_so_far": str(screen_preview.get("text_so_far") or "")[:12_000],
                        "screen_text": str(screen_preview.get("screen_text") or "")[:12_000],
                    }
                    if approval_kind == "screen" and screen_preview is not None
                    else {}
                ),
            },
        )
        now = time.monotonic()
        approval_deadline = now + timeout
        runtime_s = control.runtime_s or self.runtime_s
        # A run waiting for its owner is not using its own time, so the runtime limit does not cut the wait.
        runtime_deadline = float("inf") if waiting else control.started + runtime_s
        deadline = min(approval_deadline, runtime_deadline)
        while not control.approval_event.wait(0.1):
            if control.budget_blocked:
                self._set_approval(approval_id, "cancelled")
                if approval_id in control.screen_approval_paths:
                    self._clear_screen_approval(control, approval_id)
                self._finish(control, "failed", control.budget_blocked)
                return "budget"
            if control.cancel.is_set():
                self._set_approval(approval_id, "cancelled")
                if approval_id in control.screen_approval_paths:
                    self._clear_screen_approval(control, approval_id)
                self._finish(control, "cancelled", control.cancel_reason)
                return "cancelled"
            if time.monotonic() >= deadline:
                self._set_approval(approval_id, "expired")
                if approval_id in control.screen_approval_paths:
                    self._clear_screen_approval(control, approval_id)
                self.bus.publish(
                    control.run_id,
                    "run.approval",
                    {"approval_id": approval_id, "status": "expired"},
                )
                if runtime_deadline <= approval_deadline:
                    self._finish(
                        control, "failed", f"runtime budget spent ({runtime_s:g}s)"
                    )
                    return "runtime"
                reason = "approval_expired: owner did not approve in time"
                if approval_kind != "screen":
                    self._keep_proposal(approval_id, name, args, preview)
                    reason += (
                        f"; what it was about to do to {preview.target} is kept in this run's record"
                    )
                if control.budget_wait:
                    reason += "; run `faraday gpu extend` to add minutes"
                self._finish(
                    control, "failed", reason
                )
                return "expired"
        if control.budget_blocked:
            self._set_approval(approval_id, "cancelled")
            if approval_id in control.screen_approval_paths:
                self._clear_screen_approval(control, approval_id)
            self._finish(control, "failed", control.budget_blocked)
            return "budget"
        if control.cancel.is_set():
            if approval_id in control.screen_approval_paths:
                self._clear_screen_approval(control, approval_id)
            self._finish(control, "cancelled", control.cancel_reason)
            return "cancelled"
        with self._lock:
            decision = control.approval_decision
            control.approval_decision = None
            control.approval_id = ""
        if decision is True:
            control.last_approval_id = approval_id
            self._set_status(control.run_id, "running")
            return "approved"
        if decision == "skip":
            self._set_status(control.run_id, "running")
            return "skipped"
        if decision is False:
            if approval_id in control.screen_approval_paths:
                self._clear_screen_approval(control, approval_id)
            # The owner's "not now" is a choice, not a failure: the run stops and says so.
            reason = "you said not now"
            if control.budget_wait:
                reason += "; add minutes from the Dashboard to go on"
            self._finish(control, "cancelled", reason)
            return "denied"
        if approval_id in control.screen_approval_paths:
            self._clear_screen_approval(control, approval_id)
        self._finish(control, "failed", "approval_missing: no decision was recorded")
        return "missing"

    def _publish_tool(
        self,
        control: _Control,
        name: str,
        args: dict[str, Any],
        result: ToolResult,
        preview: ToolPreview | None,
        *,
        subagent: bool = False,
    ) -> None:
        arguments = _bounded_json(args)
        result = redact_secret_read(name, args, result)
        sensitive_target = ""
        if name == "screen_type" and isinstance(arguments, dict) and "text" in arguments:
            text = str(args.get("text") or "")
            element = None
            try:
                from . import screen_tools

                screen_state = control.screen_state
                window = (
                    screen_tools._find_window(screen_state, args.get("window"))
                    if screen_state is not None
                    else None
                )
                if window is not None:
                    element = screen_tools.a11y.focused(int(window["id"]))
            except Exception:  # noqa: BLE001 - unknown focus must redact typed text
                element = None
            if element is None:
                sensitive_target = "unknown target"
            elif element.password:
                sensitive_target = "password-like target"
            if sensitive_target:
                arguments["text"] = {
                    "redacted": sensitive_target,
                    "length": len(text),
                }
        data = {
            "tool": name,
            "arguments": arguments,
            "result": result.as_dict(),
            "kind": preview.action if preview else "invalid",
            "target": preview.target if preview else "",
        }
        if sensitive_target:
            data["target_type"] = sensitive_target
        if subagent:
            data["subagent"] = True
        else:
            control.activity.append((name, str(data["target"] or ""), bool(result.ok)))
            del control.activity[:-200]
            self._note_source(control, name, str(data["target"] or ""), result)
        if not result.ok:
            self._mood(control, "concerned")
        self.bus.publish(control.run_id, "run.tool", data)

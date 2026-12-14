"""Owner-facing controls for the workbench runtime, moved out of runtime.py.

This is a move, not a rewrite: every method keeps its name and its exact body.
The mixin is listed as a base class of AgentRuntime, so the methods bind to the
same instance attributes they always did.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import config as config_mod
from .. import seats
from .. import session as session_mod
from .. import paths
from . import convtree
from . import copy_review as copy_review_mod
from . import planned as planned_mod
from . import review as review_mod
from . import sandbox as sandbox_mod
from .checkpoint import CheckpointError, CheckpointStore
from .errors import WorkbenchError
from .events import HEARTBEAT_KIND
from .store import StoreError, _now

TERMINAL_EVENTS = ("run.done", "run.failed", "run.cancelled")
MAX_STEERS = 20
MAX_OWNER_TEXT = 4000

if TYPE_CHECKING:
    from .runtime import _Control


class _ControlsMixin:
    def inspect(self, run_id: str) -> dict[str, Any]:
        row = self.store.run(run_id)
        if row is None:
            raise WorkbenchError(404, "not_found", f"unknown run {run_id!r}")
        events = self.bus.since(run_id, 0)
        approvals = []
        for item in (
            self.store.connection()
            .execute(
                "SELECT * FROM approvals WHERE run_id = ? ORDER BY created_at",
                (run_id,),
            )
            .fetchall()
        ):
            try:
                stored = json.loads(item["payload"] or "{}")
                payload = stored if isinstance(stored, dict) else {}
            except (TypeError, ValueError):
                payload = {}
            preview = (
                payload.get("preview")
                if isinstance(payload.get("preview"), dict)
                else {}
            )
            command = (
                preview.get("command")
                if isinstance(preview.get("command"), list)
                else []
            )
            approvals.append(
                {
                    "id": item["id"],
                    "kind": item["kind"],
                    "target": item["target"],
                    "status": item["status"],
                    "created_at": item["created_at"],
                    "expires_at": item["expires_at"],
                    "tool": str(payload.get("tool") or ""),
                    "diff": str(preview.get("diff") or "")[:12_000],
                    "command": [str(part) for part in command][:64],
                    "arguments": payload.get("arguments"),
                    "network": bool(payload.get("network")),
                    "reason": str(preview.get("reason") or ""),
                    "sandbox": str(payload.get("sandbox") or ""),
                    "sandbox_note": str(payload.get("sandbox_note") or ""),
                    **(
                        {"auto": True, "auto_reason": str(payload.get("auto_reason") or "")}
                        if payload.get("auto") else {}
                    ),
                    **(
                        {"waiting": True, "waiting_note": str(payload.get("waiting_note") or "")}
                        if payload.get("waiting") else {}
                    ),
                    **({"proposed": payload["proposed"]} if isinstance(payload.get("proposed"), dict) else {}),
                    **({"action_digest": str(payload["action_digest"])} if payload.get("action_digest") else {}),
                    **(
                        {
                            "sites": [str(s) for s in payload.get("sites") or []],
                            "sites_new": [str(s) for s in payload.get("sites_new") or []],
                            **({"keys": [str(k) for k in payload["keys"]]} if payload.get("keys") else {}),
                        }
                        if payload.get("sites") else {}
                    ),
                }
            )
            if item["kind"] == "screen" and item["status"] == "pending":
                with self._lock:
                    control = self._controls.get(run_id)
                path = control.screen_approval_paths.get(str(item["id"])) if control else None
                if control is not None and path:
                    from . import screen_tools

                    picture = screen_tools.owner_picture(control.screen_state, path)
                    if picture:
                        approvals[-1]["picture"] = picture
                screen_meta = payload.get("screen")
                if isinstance(screen_meta, dict):
                    approvals[-1].update(
                        {
                            "whole_window": screen_meta.get("whole_window") is True,
                            "text_so_far": str(screen_meta.get("text_so_far") or ""),
                            "screen_text": str(screen_meta.get("screen_text") or ""),
                        }
                    )
        return {"ok": True, "run": row, "events": events[-200:], "approvals": approvals}

    def events(self, run_id: str, after: int = 0) -> dict[str, Any]:
        if self.store.run(run_id) is None:
            raise WorkbenchError(404, "not_found", f"unknown run {run_id!r}")
        events = self.bus.since(run_id, max(0, int(after)))
        return {
            "ok": True,
            "run_id": run_id,
            "events": events[:1000],
            "truncated": len(events) > 1000,
        }

    def stream_events(
        self, run_id: str, after_id: int = 0, *, heartbeat_s: float | None = None
    ):
        if self.store.run(run_id) is None:
            raise WorkbenchError(404, "not_found", f"unknown run {run_id!r}")
        after_id = max(0, int(after_id))

        def generator():
            snapshot = self.bus.since(run_id, 0)
            last_seq = 0
            for event in snapshot:
                last_seq = max(last_seq, int(event.get("seq") or 0))
                if int(event.get("id") or 0) <= after_id:
                    continue
                yield event
                if event.get("kind") in TERMINAL_EVENTS:
                    return
            row = self.store.run(run_id)
            if row is not None and row.get("status") in (
                "succeeded",
                "failed",
                "cancelled",
            ):
                return
            subscription = self.bus.subscribe(
                run_id, after=last_seq, heartbeat_s=heartbeat_s
            )
            try:
                for event in subscription:
                    if event.get("kind") == HEARTBEAT_KIND:
                        yield event
                        continue
                    if int(event.get("id") or 0) <= after_id:
                        continue
                    yield event
                    if event.get("kind") in TERMINAL_EVENTS:
                        return
            finally:
                subscription.close()

        return generator()

    def rollback_preview(self, run_id: str) -> dict[str, Any]:
        """What reverting this run would touch: its recorded steps and the files still to restore."""
        row, store = self._rollback_target(run_id)
        steps = store.steps(run_id)
        pending = [step for step in steps if not step.get("restored")]
        files = sorted({path for step in pending for path in step["paths"]})
        return {
            "ok": True,
            "run_id": run_id,
            "workspace": str(row.get("worktree") or row.get("workspace") or ""),
            "can_revert": bool(files),
            "files": files,
            "steps": len(pending),
        }

    def rollback(self, run_id: str, *, force: bool = False) -> dict[str, Any]:
        """Undo this run's file writes. Files the owner changed since are refused unless `force`."""
        row, store = self._rollback_target(run_id)
        try:
            result = store.restore(run_id, Path(str(row["worktree"] or row["workspace"])), force=bool(force))
        except CheckpointError as exc:
            raise WorkbenchError(409, "rollback_refused", str(exc)) from exc
        return {"ok": True, "run_id": run_id, "forced": bool(force), **result}

    def _rollback_target(self, run_id: str) -> tuple[dict[str, Any], CheckpointStore]:
        row = self.store.run(run_id)
        if row is None:
            raise WorkbenchError(404, "not_found", f"unknown run {run_id!r}")
        if self._checkpoint_store is None:
            raise WorkbenchError(409, "rollback_off", "checkpoints are turned off in the configuration")
        with self._lock:
            running = run_id in self._controls
        if running:
            raise WorkbenchError(409, "run_active", "stop this run before reverting it")
        if not row.get("workspace"):
            raise WorkbenchError(409, "no_workspace", "this run has no recorded folder")
        self.folder_of(run_id, Path(str(row["workspace"])))
        return row, self._checkpoint_store

    def review(self, run_id: str) -> dict[str, Any]:
        """What this run did and what went wrong, from its own record."""
        payload = self.inspect(run_id)
        return review_mod.review(payload["run"], self.bus.since(run_id, 0), payload["approvals"])

    def _copy_of(self, run_id: str) -> tuple[Path, str, str]:
        row = self.store.run(run_id)
        if row is None:
            raise WorkbenchError(404, "not_found", f"unknown run {run_id!r}")
        if not row.get("worktree"):
            raise WorkbenchError(409, "no_copy", "this conversation works in the project folder itself")
        return Path(str(row["workspace"])), str(row["session_id"]), str(row["worktree"])

    def folder_of(self, run_id: str, project: Path) -> Path:
        """Where a run of `project` works: its conversation's own copy, or the project itself."""
        row = self.store.run(run_id)
        if row is None or str(row.get("workspace")) != str(project):
            raise WorkbenchError(404, "not_found", f"unknown run {run_id!r} in this project")
        if not row.get("worktree"):
            return project
        try:
            there = convtree.state(project, str(row["session_id"]))
        except convtree.Unavailable as exc:
            raise WorkbenchError(409, "worktree_unavailable", str(exc)) from exc
        if there is None or str(there.tree.path) != row["worktree"]:
            raise WorkbenchError(409, "worktree_gone", "this conversation's own copy of the project was removed")
        return there.tree.path

    @contextlib.contextmanager
    def _both_folders(self, project: Path, worktree: str):
        """Hold the project and the copy, so no run starts in either while files move between them."""
        keys = {str(project), worktree}
        with self._lock:
            if keys & self._workspaces:
                raise WorkbenchError(409, "workspace_busy", "a run is at work there; stop it or wait for it")
            self._workspaces |= keys
        try:
            yield
        except convtree.Unavailable as exc:
            raise WorkbenchError(409, "copy_refused", str(exc)) from exc
        finally:
            with self._lock:
                self._workspaces -= keys

    def copy(self, run_id: str) -> dict[str, Any]:
        """What is in this conversation's own copy and not in the project yet."""
        project, session_id, _worktree = self._copy_of(run_id)
        try:
            found = convtree.offer(project, session_id)
        except convtree.Unavailable as exc:
            raise WorkbenchError(409, "copy_refused", str(exc)) from exc
        shown = copy_review_mod.status(self.cfg, project, found.digest)
        payload = {
            "ok": True, "run_id": run_id, "project": str(project), "path": str(found.tree.path),
            "branch": found.tree.branch, "files": found.files, "diff": found.diff, "cut": found.cut,
            "digest": found.digest, "review": shown, "withheld": False,
        }
        if shown["guarded"] and not shown["approved"]:
            # Nothing is shown until a cloud reviewer has approved this exact change.
            payload.update({"files": [], "diff": "", "withheld": True})
        return payload

    def copy_review(self, run_id: str) -> dict[str, Any]:
        """Ask the cloud reviewers to read this copy's change. Their approval is for that exact change only."""
        project, session_id, worktree = self._copy_of(run_id)
        try:
            found = convtree.offer(project, session_id)
        except convtree.Unavailable as exc:
            raise WorkbenchError(409, "copy_refused", str(exc)) from exc
        done = copy_review_mod.review(self.cfg, project, found.digest, found.diff, found.cut, worktree)
        return {"run_id": run_id, "digest": found.digest, **done, "review": copy_review_mod.status(self.cfg, project, found.digest)}

    def copy_bring(self, run_id: str, digest: str) -> dict[str, Any]:
        """The owner's press: put the shown work in the project as uncommitted edits."""
        project, session_id, worktree = self._copy_of(run_id)
        copy_review_mod.require(self.cfg, project, digest)
        with self._both_folders(project, worktree):
            found = convtree.bring(project, session_id, digest)
        return {"ok": True, "run_id": run_id, "files": found.files, "project": str(project)}

    def copy_drop(self, run_id: str) -> dict[str, Any]:
        """The owner's press: remove the copy's folder. Its branch stays."""
        project, session_id, worktree = self._copy_of(run_id)
        with self._both_folders(project, worktree):
            tree = convtree.drop(project, session_id)
        return {"ok": True, "run_id": run_id, "branch": tree.branch}

    def cancel(self, run_id: str, *, reason: str = "") -> dict[str, Any]:
        """Stop a run. `reason` is for a stop that was not the owner's, such as the caller's time limit."""
        row = self.store.run(run_id)
        if row is None:
            raise WorkbenchError(404, "not_found", f"unknown run {run_id!r}")
        with self._lock:
            control = self._controls.get(run_id)
        if control is None:
            return {"ok": True, "cancelled": False, "run": row}
        if reason and not control.cancel.is_set():
            control.cancel_reason = reason[:200]
        control.cancel.set()
        cancelled_approval = ""
        with self._lock:
            if control.approval_id:
                cancelled_approval = control.approval_id
                self._set_approval(control.approval_id, "cancelled")
                control.approval_decision = False
                control.approval_event.set()
        if cancelled_approval in control.screen_approval_paths:
            self._clear_screen_approval(control, cancelled_approval)
        if control.thread is not None:
            control.thread.join(timeout=2.0)
        current = self.store.run(run_id) or row
        return {
            "ok": True,
            "cancelled": current.get("status") == "cancelled",
            "run": current,
        }

    def approve(
        self,
        run_id: str,
        approval_id: str,
        approved: Any,
        *,
        remember: bool = False,
        owner_press: bool = False,
        grant_run: bool = False,
        action_digest: str | None = None,
    ) -> dict[str, Any]:
        # `remember` is delegate consent; `grant_run` covers non-network local
        # writes and shell runs for this single turn only; screen approvals use owner_press.
        # "skip" declines this one call and lets the run continue: the model is
        # told the call was refused. False still ends the run (the owner said stop).
        if not isinstance(approved, bool) and approved != "skip":
            raise WorkbenchError(
                400, "invalid_approval", "approved must be true, false or \"skip\""
            )
        row, control = self._pending(run_id, approval_id)
        try:
            raw_payload = row.get("payload") if isinstance(row, dict) else row["payload"]
            row_payload = json.loads(raw_payload or "{}")
        except (KeyError, TypeError, ValueError):
            row_payload = {}
        if not isinstance(row_payload, dict):
            row_payload = {}
        if action_digest is not None:
            stored_digest = str(row_payload.get("action_digest") or "")
            if not stored_digest or not hmac.compare_digest(stored_digest, str(action_digest)):
                raise WorkbenchError(
                    409,
                    "digest_mismatch",
                    "This action changed since approval was requested.",
                )
        if row["kind"] == "screen":
            if owner_press is not True:
                raise WorkbenchError(
                    403, "owner_press_required", "screen approval needs a one-time owner press"
                )
            if approved == "skip":
                raise WorkbenchError(
                    400, "invalid_approval", "screen approval cannot be skipped automatically"
                )
        if row["kind"] == "question" and approved is True:
            raise WorkbenchError(
                400, "invalid_approval", "a question needs an answer, not an approval"
            )
        status = "approved" if approved is True else "denied"
        self._set_approval(approval_id, status)
        if row["kind"] == "screen" and approved is not True:
            self._clear_screen_approval(control, approval_id)
        if remember and approved is True and row["kind"] == "delegate" and str(row["target"] or "").startswith("ask:"):
            from . import consent as consent_mod

            consent_mod.grant(self.cfg, str(self._home(control)), str(row["target"]).split(":", 1)[1])
        run_granted = False
        if grant_run and approved is True and row["kind"] in planned_mod.PLANNABLE:
            if not bool(row_payload.get("network")):
                control.grant_run_kinds.update(planned_mod.PLANNABLE)
                run_granted = True
        if approved is True or approved == "skip":
            self._set_status(run_id, "running")
        with contextlib.suppress(StoreError):
            self.bus.publish(
                run_id, "run.approval", {"approval_id": approval_id, "status": status}
            )
        from ..control.security_api import record_audit_event

        record_audit_event(
            "workbench.approval.decided",
            "owner",
            {
                "run_id": run_id,
                "approval_id": approval_id,
                "kind": row["kind"],
                "status": status,
                "digest_checked": action_digest is not None,
            },
            home=self._home(control),
        )
        control.approval_decision = approved
        control.approval_event.set()
        return {
            "ok": True,
            "approved": approved,
            "grant_run": run_granted,
            "run_id": run_id,
            "approval_id": approval_id,
        }

    @staticmethod
    def _clear_screen_approval(control: _Control, approval_id: str) -> None:
        path = control.screen_approval_paths.pop(approval_id, None)
        if path is None:
            return
        from . import screen_tools

        screen_tools.clear_pending(control.screen_state, path)

    def _pending(self, run_id: str, approval_id: str) -> tuple[Any, _Control]:
        """The pending approval or question, and the run that waits for it."""
        row = (
            self.store.connection()
            .execute(
                "SELECT * FROM approvals WHERE id = ? AND run_id = ?",
                (approval_id, run_id),
            )
            .fetchone()
        )
        if row is None:
            raise WorkbenchError(
                404, "not_found", "approval was not found for this run"
            )
        if row["status"] == "expired":
            raise WorkbenchError(
                410, "approval_expired", "approval expired; nothing ran"
            )
        if row["status"] != "pending":
            raise WorkbenchError(
                409, "approval_used", f"approval is already {row['status']}"
            )
        if self._expired(row["expires_at"]):
            self._set_approval(approval_id, "expired")
            raise WorkbenchError(
                410, "approval_expired", "approval expired; nothing ran"
            )
        with self._lock:
            control = self._controls.get(run_id)
        if control is None or control.approval_id != approval_id:
            raise WorkbenchError(
                409, "approval_stale", "the run is no longer waiting for this approval"
            )
        return row, control

    def answer(self, run_id: str, approval_id: str, text: Any) -> dict[str, Any]:
        """Answer a question the run asked, and let it continue."""
        said = self._owner_text(text, "answer")
        row, control = self._pending(run_id, approval_id)
        if row["kind"] != "question":
            raise WorkbenchError(409, "not_a_question", "this is an approval, not a question")
        self._refuse_private(control, said)
        self._set_approval(approval_id, "answered")
        self._set_status(run_id, "running")
        with contextlib.suppress(StoreError):
            self.bus.publish(
                run_id,
                "run.approval",
                {"approval_id": approval_id, "status": "answered", "answer": said},
            )
        control.answer_text = said
        control.approval_decision = "answered"
        control.approval_event.set()
        return {"ok": True, "run_id": run_id, "approval_id": approval_id, "answer": said}

    def steer(self, run_id: str, text: Any) -> dict[str, Any]:
        """Say something to a run while it works; it is read before the next step."""
        said = self._owner_text(text, "message")
        if self.store.run(run_id) is None:
            raise WorkbenchError(404, "not_found", f"unknown run {run_id!r}")
        with self._lock:
            control = self._controls.get(run_id)
            if control is None or control.finished or control.steering_closed or control.cancel.is_set():
                raise WorkbenchError(409, "run_finished", "the run is no longer listening")
            self._refuse_private(control, said)
            if control.steers >= MAX_STEERS:
                raise WorkbenchError(
                    429, "too_many_messages", f"a run takes at most {MAX_STEERS} messages"
                )
            control.steers += 1
            control.steering.append(said)
        with contextlib.suppress(StoreError):
            self.bus.publish(run_id, "run.steer", {"text": said})
        return {"ok": True, "run_id": run_id, "text": said}

    def _refuse_private(self, control: _Control, text: str) -> None:
        # The seat was chosen from the first prompt. A run that was not made private may be
        # answered by a hosted model, so later words get the check the prompt got.
        if getattr(control.resolution, "private", False):
            return
        if seats.sensitive(self.cfg, text):
            raise WorkbenchError(
                409,
                "private_text",
                "this mentions something you marked private, and this run is not private; "
                "start a private run for it",
            )

    @staticmethod
    def _owner_text(text: Any, what: str) -> str:
        if not isinstance(text, str) or not text.strip():
            raise WorkbenchError(400, f"invalid_{what}", f"the {what} is empty")
        if len(text) > MAX_OWNER_TEXT:
            raise WorkbenchError(
                413, f"invalid_{what}", f"the {what} is longer than {MAX_OWNER_TEXT} characters"
            )
        return text.strip()

    def _take_steering(
        self, control: _Control, messages: list[dict[str, Any]], *, closing: bool = False
    ) -> bool:
        """Move what the owner said into the conversation; close the door if there is nothing."""
        with self._lock:
            said, control.steering = control.steering, []
            control.sources += said
            if closing and not said:
                control.steering_closed = True
        if not said:
            return False
        for text in said:
            messages.append(
                {"role": "user", "content": f"[the owner, while you work] {text}"}
            )
        with contextlib.suppress(OSError, session_mod.SessionError):
            record = session_mod.load_session(
                control.session_id, directory=control.sessions_dir or paths.sessions_dir()
            )
            record["transcript"] = [
                *(record.get("transcript") or []),
                *({"role": "user", "content": text} for text in said),
            ]
            record["updated_at"] = _now()
            session_mod.save_session(record, directory=control.sessions_dir or paths.sessions_dir())
            control.record = record
        return True

    def sandbox_mode(self, mode: str) -> str:
        """The configured sandbox, read-only in plan mode, off when unusable."""
        return self.sandbox_state(mode)[0]

    def _require_sandbox(self, mode: str) -> None:
        """On Linux a write-capable run does not start without its sandbox.

        Setting `workbench.runtime.sandbox: off` is the explicit way to run without one.
        """
        if mode == "plan" or not sys.platform.startswith("linux"):
            return
        if os.environ.get("FARADAY_ALLOW_NO_SANDBOX") == "1":
            return  # an explicit, per-process opt-out (the test suite sets it)
        wanted = str(
            config_mod.get(self.cfg, "workbench", "runtime", "sandbox", default="workspace-write")
        ).strip()
        if wanted == "off" or sandbox_mod.available():
            return
        _ok, why = sandbox_mod.diagnose()
        if sys.platform == "darwin":
            raise WorkbenchError(
                503,
                "sandbox_unavailable",
                "Faraday keeps commands in a sandbox, and the macOS sandbox (sandbox-exec) is not usable here. "
                + (why or "Check the detail line above for why."),
            )
        raise WorkbenchError(
            503,
            "sandbox_unavailable",
            "Faraday keeps commands in a sandbox, and bubblewrap is not usable here. "
            + (why or "Install it (`sudo apt install bubblewrap`) and try again."),
        )

    def sandbox_state(self, mode: str) -> tuple[str, str]:
        """(sandbox mode, note): the note says why a configured sandbox is off.

        A missing bwrap used to turn the sandbox off silently; the owner sees
        the note on the run header and on every approval instead.
        """
        wanted = str(
            config_mod.get(self.cfg, "workbench", "runtime", "sandbox", default="workspace-write")
        ).strip()
        if wanted not in sandbox_mod.MODES:
            wanted = "workspace-write"
        if wanted == "off":
            return "off", ""
        if not sandbox_mod.available():
            return "off", (
                f"sandbox {wanted} is configured but bwrap is unavailable; "
                "commands run without a sandbox"
            )
        return ("read-only" if mode == "plan" else wanted), ""

    def limits(self, mode: str) -> tuple[int, float]:
        """(max_steps, runtime_s) for one mode; a mode may override either."""
        override = self._modes.get(mode) if isinstance(self._modes.get(mode), dict) else {}
        steps = max(1, int(override.get("max_steps") or self.max_steps))
        runtime = max(0.01, float(override.get("runtime_s") or self.runtime_s))
        return steps, runtime

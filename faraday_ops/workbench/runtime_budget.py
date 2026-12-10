"""Budget, retry, finish and lease methods for the workbench runtime, moved out of runtime.py.

This is a move, not a rewrite: every method keeps its name and its exact body.
The mixin is listed as a base class of AgentRuntime, so the methods bind to the
same instance attributes they always did.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import budget as budget_mod
from .. import config as config_mod
from .. import eye_publish
from .. import paths
from .. import session as session_mod
from .. import sprint as sprint_mod
from . import claims as claims_mod
from . import failure as failure_mod
from . import pace as pace_mod
from . import planned as planned_mod
from . import unused as unused_mod
from .model import (
    ModelCancelled,
    ModelError,
    ModelReply,
    ModelUnavailable,
)
from .reasoning import ReasoningStreamFilter, strip_reasoning
from .runtime_common import _final_mood
from .store import StoreError, _now

if TYPE_CHECKING:
    from .runtime import _Control


class _BudgetMixin:
    """Budget, retry, finish and lease methods moved out of AgentRuntime."""
    @staticmethod
    def _mood(control: _Control, mood: str) -> None:
        """Tell the eye how this run feels; queued, so the worker never waits."""
        eye_publish.report(f"run:{control.run_id}", mood)

    def _delta(self, control: _Control, text: str) -> None:
        chunk = str(text or "")
        if chunk and not control.cancel.is_set():
            self._mood(control, "speaking")
            for start in range(0, len(chunk), 4000):
                self.bus.publish_delta(control.run_id, chunk[start : start + 4000])

    def _stop_for_budget(self, control: _Control) -> bool:
        if not control.budget_blocked:
            return False
        self._finish(control, "failed", control.budget_blocked)
        return True

    def _stop_for_gpu_budget(self, control: _Control) -> bool:
        """When the GPU budget is reached, ask the owner to extend it instead of failing the run.

        Returns True when the run should stop (denied, expired, cancelled, or the extension failed),
        False when it may carry on (the owner approved and today's allowance was extended).
        """
        if not control.budget_wait:
            return False
        step = budget_mod.extend_step(self.cfg)
        reason = (
            f"Daily GPU budget reached: {self._gpu_minutes_used(control):.0f} of {self._effective_cap(control):.0f} "
            f"minutes used. Extend today by {step:g} minutes? This costs wear on the card "
            "(more heat and fan time), not money."
        )
        hint = "run `faraday gpu extend` to add minutes"
        approval_id = self._request_gpu_extend(control, step, reason)
        outcome = self._wait_for_gpu_approval(control, approval_id)
        if outcome != "approved":
            why = {
                "denied": "the owner declined to extend it",
                "skipped": "extensions are not granted automatically",
                "expired": "no one answered in time",
            }.get(outcome, "the extension was not granted")
            self._finish(control, "failed", f"{control.budget_wait}; {why}; {hint}")  # a no-op if the wait already ended the run
            return True
        try:
            summary = budget_mod.extend(self.cfg, step, path=self._budget_path)
        except (ValueError, budget_mod.BudgetError, OSError) as exc:
            self._finish(control, "failed", f"{control.budget_wait}; the extension failed ({exc}); {hint}")
            return True
        control.budget_wait = ""
        control.budget_blocked = ""
        if control.monitor is not None:
            control.monitor.rearm(summary["cap"])
        self.bus.publish(control.run_id, "run.gpu_extended", {"cap": summary["cap"], "minutes_added": step})
        return False

    def _gpu_minutes_used(self, control: _Control) -> float:
        """Today's measured GPU minutes from the budget file."""
        try:
            state = budget_mod.load_state(self.cfg, path=self._budget_path)
            return budget_mod.spent_minutes(state, budget_mod.local_day(self.cfg))
        except Exception:  # noqa: BLE001 - only used for the wording of the prompt
            return float(control.budget.get("minutes") or 0.0)

    def _effective_cap(self, control: _Control) -> float:
        """Today's allowance including any extension (daily_cap already adds it)."""
        try:
            return budget_mod.daily_cap(self.cfg, path=self._budget_path)
        except Exception:  # noqa: BLE001 - only used for the wording of the prompt
            return float(control.budget.get("cap") or 0.0)

    def _request_gpu_extend(
        self, control: _Control, step: int, reason: str
    ) -> str | None:
        """Create a gpu-kind approval and return its id."""
        approval_id = f"ap-{secrets.token_hex(8)}"
        timeout = self.approval_timeout_s
        expires = datetime.now(UTC) + timedelta(seconds=timeout)
        preview_payload = {
            "action": "gpu",
            "target": "today's GPU budget",
            "diff": reason,
            "command": [],
        }
        payload = {
            "tool": "gpu_budget",
            "arguments": {"minutes": step},
            "preview": preview_payload,
            "network": False,
            "sandbox": control.sandbox,
            "sandbox_note": control.sandbox_note,
        }
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO approvals (id, run_id, kind, target, payload, status, created_at, expires_at) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
                (
                    approval_id,
                    control.run_id,
                    "gpu",
                    "today's GPU budget",
                    json.dumps(payload, default=str),
                    _now(),
                    expires.isoformat(),
                ),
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
                "tool": "gpu_budget",
                "kind": "gpu",
                "target": "today's GPU budget",
                "diff": reason[:12_000],
                "command": [],
                "expires_at": expires.isoformat(),
                "arguments": {"minutes": step},
                "reason": reason,
                "network": False,
                "sandbox": control.sandbox,
                "sandbox_note": control.sandbox_note,
            },
        )
        return approval_id

    def _wait_for_gpu_approval(self, control: _Control, approval_id: str) -> str:
        """Wait for a gpu-kind approval decision.

        Unlike the regular approval wait loop, this does NOT cancel on
        ``control.budget_blocked`` because that is exactly what we are asking
        about.
        """
        timeout = self.approval_timeout_s
        now = time.monotonic()
        approval_deadline = now + timeout
        runtime_s = control.runtime_s or self.runtime_s
        runtime_deadline = control.started + runtime_s
        deadline = min(approval_deadline, runtime_deadline)
        while not control.approval_event.wait(0.1):
            if control.cancel.is_set():
                self._set_approval(approval_id, "cancelled")
                self._finish(control, "cancelled", control.cancel_reason)
                return "cancelled"
            if time.monotonic() >= deadline:
                self._set_approval(approval_id, "expired")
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
                return "expired"
        with self._lock:
            decision = control.approval_decision
            control.approval_decision = None
            control.approval_id = ""
        if decision is True:
            self._set_status(control.run_id, "running")
            return "approved"
        if decision == "skip":
            self._set_status(control.run_id, "running")
            return "skipped"
        if decision is False:
            return "denied"
        return "missing"

    @staticmethod
    def _spent_s(control: _Control) -> float:
        return time.monotonic() - control.started

    def _warn_budget(self, control: _Control, max_steps: int, content: str) -> str:
        """Return *content* with a [budget: ...] note appended when the step budget is running low.

        Two thresholds fire:
        - at 75 % of the budget (ceil(0.75 × max_steps)) the model is told to
          finish verification and commit, or report what remains;
        - at max_steps − 1 a second note says how many steps remain so the
          model can wrap up before the run is cut off.
        """
        import math

        remaining = max_steps - control.steps
        if remaining <= 0:
            return content
        threshold = math.ceil(0.75 * max_steps)
        # First warning at the 75 % mark.
        if control.steps == threshold:
            content += (
                f"\n[budget: {remaining} {'step' if remaining == 1 else 'steps'} left of {max_steps}. "
                "Finish verification, commit only if the task asks for a commit, or report what remains.]"
            )
        # Second warning at max_steps − 1 so the model can wrap up before the run stops.
        elif control.steps == max_steps - 1:
            content += (
                f"\n[budget: {remaining} {'step' if remaining == 1 else 'steps'} left of {max_steps}. "
                "Wrap up now; the run will stop after this step.]"
            )
        return content

    def _budget_blocked(self, control: _Control, reason: str) -> None:
        if not control.budget_wait:
            control.budget_wait = reason

    def _settle_budget(self, control: _Control) -> dict[str, Any]:
        """Stop live sampling and fold the final reading into the daemon store."""
        if control.budget_settled:
            return control.budget
        control.budget_settled = True
        if control.hosted_only:
            return control.budget
        monitor = control.monitor
        if monitor is not None:
            monitor.stop()
        errors = list(getattr(monitor, "errors", []) or [])
        budget = dict(control.budget)
        try:
            result = self.gpu_record(
                self.cfg,
                path=self._budget_path,
                sample=self.gpu_sampler(),
                seconds=self.gpu_sample_s,
            )
            total = float(result.get("minutes") or budget.get("minutes") or 0.0)
            cap = float(
                result.get("cap") or budget.get("cap") or budget_mod.daily_cap(self.cfg)
            )
            budget.update(
                {
                    "minutes": total,
                    "cap": cap,
                    "remaining": round(max(0.0, cap - total), 2),
                    "day": result.get("day") or budget.get("day"),
                    "sample": result.get("sample") or budget.get("sample"),
                    "run_minutes": round(
                        max(0.0, total - control.budget_start_minutes), 2
                    ),
                    "recorded_at": _now(),
                }
            )
        except Exception as exc:  # noqa: BLE001 - accounting failure is visible, not fatal
            budget["error"] = f"{type(exc).__name__}: {exc}"
            budget["recorded_at"] = _now()
        if errors:
            budget["errors"] = errors
        control.budget = budget
        return budget

    def _wrap_up(self, control: _Control, messages: list[dict[str, Any]], why: str) -> str:
        """One last model call, no tools, so a run that cannot continue still reports.

        Measured 2026-11-26: two open-ended runs spent 60 steps and 3.8M prompt tokens
        and returned nothing, discarding everything they had found.
        """
        ask = (
            f"Stop: {why}. Reply now with a concise report in this form: what you verified "
            "(with the evidence), what you tried that failed, and what remains undone. If the task "
            "had numbered steps, mark each one done, blocked or skipped. "
            "Do not call tools and do not claim anything you did not verify."
        )
        try:
            reasoning = ReasoningStreamFilter()

            def relay(text: str) -> None:
                visible = reasoning.feed(text)
                if visible:
                    self._delta(control, visible)

            reply = control.model.chat(
                [*messages, {"role": "user", "content": ask}],
                [],
                on_delta=relay,
                should_cancel=control.cancel.is_set,
            )
            tail = reasoning.flush()
            if tail:
                self._delta(control, tail)
        except Exception:  # noqa: BLE001 - a failed wrap-up must not hide the original reason
            return ""
        return strip_reasoning(reply.text)

    def _model_retry_delays(self) -> list[float]:
        """Seconds to wait before each retry of a model call that found no model (2 retries by default)."""
        raw = config_mod.get(self.cfg, "workbench", "runtime", "model_retry_s", default=None)
        if raw is None:
            return [2.0, 8.0]
        try:
            return [max(0.0, float(x)) for x in raw]
        except (TypeError, ValueError):
            return [2.0, 8.0]

    def _chat_with_retry(self, control: Any, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelReply:
        """One model call; an unreachable model (a timeout, a busy endpoint) is retried before the run fails.

        A long investigation must not end because one call timed out while another job held the
        model. Only ModelUnavailable is retried: an error the provider returned about the request is not.
        """
        delays = self._model_retry_delays()
        attempts = len(delays) + 1
        for attempt in range(1, attempts + 1):
            try:
                reasoning = ReasoningStreamFilter()
                watched = [pace_mod.Ramble()]

                def relay(text: str) -> None:
                    visible = reasoning.feed(text)
                    if visible:
                        watched[0].feed(visible)
                        self._delta(control, visible)

                def ask(stop: Callable[[], bool]) -> ModelReply:
                    ramble = watched[0] = pace_mod.Ramble()
                    over = control.rambles >= pace_mod.RAMBLE_STOPS or not tools
                    try:
                        return control.model.chat(
                            messages, tools, on_delta=relay,
                            should_cancel=lambda: stop() or (ramble.tripped and not over),
                        )
                    except ModelCancelled:
                        if ramble.tripped and not over and not control.cancel.is_set():
                            raise pace_mod.Rambling(ramble.text) from None
                        raise

                reply = self._giving_way(control, ask)
                tail = reasoning.flush()
                if tail:
                    self._delta(control, tail)
                return ModelReply(
                    strip_reasoning(reply.text),
                    reply.tool_calls,
                    reply.usage,
                    reply.truncated,
                )
            except ModelUnavailable as exc:
                if attempt == attempts:
                    raise ModelUnavailable(f"{exc} (after {attempts} attempts)") from exc
                self.bus.publish(
                    control.run_id,
                    "run.model_retry",
                    {"attempt": attempt, "of": attempts, "wait_s": delays[attempt - 1], "error": str(exc)[:300]},
                )
                if control.cancel.wait(delays[attempt - 1]):
                    raise ModelCancelled("run cancelled while waiting to retry the model") from exc
        raise ModelError("unreachable")  # pragma: no cover - the loop always returns or raises

    def _finish(
        self, control: _Control, status: str, reason: str, *, text: str = ""
    ) -> None:
        with self._lock:
            if control.finished:
                return
            control.finished = True
        budget = self._settle_budget(control)
        if status == "failed":
            text = failure_mod.ensure_text(text, reason, control.activity, control.last_text)
        elif status == "succeeded" and text:
            with contextlib.suppress(OSError, ValueError):
                missing = claims_mod.missing_claimed_files(text, Path(control.workspace))
                if missing:
                    text = text.rstrip() + claims_mod.warning(missing)
        if status in ("succeeded", "failed") and text:
            with contextlib.suppress(OSError, ValueError):
                text = text.rstrip() + self._made_up(control)
                if status == "succeeded" and self._claims_unchanged(control, text):
                    text = text.rstrip() + claims_mod.unchanged_warning()
                if status == "succeeded" and (unused := self._unused(control)):
                    text = text.rstrip() + unused_mod.warning(unused)
        if status == "succeeded" and control.project is not None:
            text = text.rstrip() + self._where_it_is(control)
        plan_items: list[dict[str, str]] = []
        if status == "succeeded" and control.request.mode == "plan":
            plan_items = planned_mod.parse(text)
            with contextlib.suppress(OSError, planned_mod.PlanError):
                planned_mod.save(
                    control.run_id,
                    str(Path(control.request.workspace).expanduser().resolve()),
                    plan_items,
                )
        if text:
            try:
                try:
                    record = session_mod.load_session(
                        control.session_id, directory=control.sessions_dir or paths.sessions_dir()
                    )
                except session_mod.SessionError:
                    record = dict(control.record)
                transcript = list(record.get("transcript") or [])
                cleaned = strip_reasoning(str(text))
                if cleaned:
                    transcript.append({"role": "assistant", "content": cleaned})
                record["transcript"] = transcript
                record["updated_at"] = _now()
                session_mod.save_session(record, directory=control.sessions_dir or paths.sessions_dir())
                control.record = record
            except (OSError, session_mod.SessionError):
                pass
        kind = (
            "run.done"
            if status == "succeeded"
            else "run.cancelled"
            if status == "cancelled"
            else "run.failed"
        )
        self._mood(control, _final_mood(kind, reason))
        with contextlib.suppress(StoreError):
            self.bus.publish(
                control.run_id,
                kind,
                {
                    "status": status,
                    "reason": reason,
                    "text": strip_reasoning(text)[:12_000],
                    "budget": budget,
                    "steps": control.steps,
                    "usage": dict(control.usage),
                    "model": str(getattr(control.model, "answered_by", "") or control.model_name),
                    **({"passed_over": list(control.passed_over)} if control.passed_over else {}),
                    **({"planned": plan_items} if control.request.mode == "plan" and status == "succeeded" else {}),
                },
            )
        try:
            self.store.set_outcome(control.run_id, status, reason=reason, budget=budget)
        finally:
            with self._lock:
                self._workspaces.discard(str(control.workspace))

    def _take_lease_again(self, control: _Control) -> None:
        if control.cancel.is_set():
            return
        try:
            lease = sprint_mod.acquire(
                self._gpu_lease_path, sprint_mod.INTERACTIVE, pid=os.getpid(),
                ttl_s=max(300.0, control.runtime_s + self.approval_timeout_s + 60.0),
                interactive=True, after_front=True,
            )
        except OSError:
            return
        if not lease.get("ok"):
            return
        with self._lock:
            if self._gpu_token == control.lease_token:
                self._gpu_token = str(lease["token"])
            control.lease_token = str(lease["token"])
            control.lease_pending = False

    def _release_lease(self, token: str) -> None:
        if not token:
            return
        with self._lock:
            if self._gpu_token == token:
                self._gpu_token = None
        with contextlib.suppress(OSError):
            sprint_mod.release(
                self._gpu_lease_path, sprint_mod.INTERACTIVE, token=token
            )

    @staticmethod
    def _expired(value: Any) -> bool:
        if not value:
            return False
        try:
            expires = datetime.fromisoformat(str(value))
        except ValueError:
            return True
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        return datetime.now(UTC) >= expires


class _GpuBudgetMonitor:
    """Fold live GPU samples into the daemon's daily budget store.

    The daemon's monitor does the same job for a sprint; the workbench cannot
    reuse that object because it also writes a sprint heartbeat and renews a
    sprint lease. It does reuse the policy functions: ``sample_gpu``,
    ``record_sample`` and ``daily_cap``.
    """

    def __init__(
        self,
        *,
        cfg: dict[str, Any],
        path: Path,
        interval: float,
        sampler: Callable[[], budget_mod.GpuSample],
        record: Callable[..., dict[str, Any]],
        cap: float,
        on_blocked: Callable[[str], None],
    ) -> None:
        self.cfg = cfg
        self.path = path
        self.interval = max(0.01, float(interval))
        self.sampler = sampler
        self.record = record
        self.cap = float(cap)
        self.on_blocked = on_blocked
        self.errors: list[str] = []
        self.blocked = False
        self.hold = False  # the GPU is at work for another run, which counts its own minutes
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name="workbench-gpu-budget", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=10)

    def beat(self) -> None:
        try:
            result = self.record(
                self.cfg,
                path=self.path,
                sample=self.sampler(),
                seconds=self.interval,
            )
        except Exception as exc:  # noqa: BLE001 - accounting must not kill the run
            self.errors.append(f"{type(exc).__name__}: {exc}")
            return
        minutes = float(result.get("minutes") or 0.0)
        self.cap = float(result.get("cap") or self.cap)  # the effective cap: today's extension counts
        if minutes >= self.cap and not self.blocked:
            self.blocked = True
            self.on_blocked(
                f"{minutes:.0f} GPU minutes reached the daily cap {self.cap:.0f}"
            )

    def rearm(self, cap: float) -> None:
        """After an extension: watch for the new cap."""
        self.cap = float(cap)
        self.blocked = False

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            if not self.hold:
                self.beat()

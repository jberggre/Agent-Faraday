"""Start/preflight/session/until lifecycle mixin for AgentRuntime."""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

from .. import budget as budget_mod
from .. import config as config_mod
from .. import eye_publish
from .. import paths
from .. import seats
from .. import session as session_mod
from .. import sprint as sprint_mod
from ..safety.route_explain import explain_route, format_route_banner
from . import catalogue, convtree
from . import copy_review as copy_review_mod
from . import planned as planned_mod
from . import until as until_mod
from .errors import WorkbenchError
from .model import ModelError, _is_hosted, effective_spec, resolve_api_key
from .runtime_types import (
    _PENDING_LEASE,
    RunRequest,
    _Control,
    _effective_model,
    _passed_over_local,
)
from .store import StoreError, _now
from .tools import ToolContext


def _runtime_mod() -> Any:
    return sys.modules.get(f"{__package__}.runtime")


class _LaunchMixin:
    @staticmethod
    def _agreed_plan(request: RunRequest, workspace: Path) -> frozenset[tuple[str, str]]:
        """The exact approvals the owner gave with a plan, or none."""
        if not request.plan_run_id and not request.plan_items:
            return frozenset()
        if request.mode != "build":
            raise WorkbenchError(400, "invalid_plan", "plan approvals are for the build that follows a plan")
        try:
            return planned_mod.agreed(
                request.plan_run_id,
                str(workspace),
                [{"kind": kind, "target": target} for kind, target in request.plan_items],
            )
        except planned_mod.PlanError as exc:
            raise WorkbenchError(400, "invalid_plan", str(exc)) from exc

    def _allow_until(self, request: RunRequest) -> None:
        if not request.until:
            return
        why = ""
        if len(request.until) > until_mod.MAX_COMMAND:
            why = f"the check is longer than {until_mod.MAX_COMMAND} characters"
        elif request.mode == "plan":
            why = "a plan changes nothing, so there is nothing to check"
        elif self.sandbox_state(request.mode)[0] != "workspace-write":
            why = "the check runs what the model wrote, so it needs the sandbox"
        if why:
            raise WorkbenchError(400, "until_refused", why)

    def _check_until(self, control: _Control, ctx: ToolContext, text: str) -> tuple[str, str]:
        """Run the owner's check. (what to ask the model next, or "" when the run is over; the report)"""
        tmod = getattr(_runtime_mod(), "time", time)
        check = control.check
        left = control.runtime_s - (tmod.monotonic() - control.started)
        self._mood(control, "working")
        outcome = check.run(ctx, left)
        with contextlib.suppress(StoreError):
            self.bus.publish(control.run_id, "run.check", outcome)
        if control.cancel.is_set():
            self._finish(control, "cancelled", control.cancel_reason)
            return "", ""
        if outcome["ok"]:
            return "", text.rstrip() + check.passed()
        why = check.gives_up()
        if not why:
            return check.ask(outcome), ""
        self._finish(
            control, "failed", why,
            text=f"{text.rstrip()}\n\nThe check does not pass: {why}. Its last output:\n\n```\n{outcome['tail']}\n```",
        )
        return "", ""

    def _wants_tree(self, request: RunRequest, project: Path, earlier: list[dict[str, Any]], own_tree: bool) -> bool:
        """A conversation works where it began: in its worktree, or in the project itself."""
        if copy_review_mod.guarded(self.cfg, project):
            return True  # a guarded project is only ever worked on in a copy, whoever asked
        began = [
            row for row in earlier
            if row.get("workspace") == str(project) and (row.get("budget") or {}).get("allowed", True)
        ]
        if began:
            return any(row.get("worktree") for row in began)
        return own_tree and request.worktree != "off" and config_mod.get(
            self.cfg, "workbench", "runtime", "worktree_per_conversation", default=False
        ) is True

    @staticmethod
    def _home(control: _Control) -> Path | None:
        """The folder the owner knows this run by; its tools may work in a worktree of it."""
        return getattr(control, "project", None) or getattr(control, "workspace", None)

    def _build_route_explanation(
        self,
        resolution: Any,
        request: RunRequest,
        chat_spec: dict[str, Any],
        hosted_fn: Any,
    ) -> tuple[Any, str]:
        is_hosted = hosted_fn(chat_spec)
        data_boundary = "local" if (resolution.private or not is_hosted) else "external_cloud"
        web_grounding = bool(
            not resolution.private
            and (
                chat_spec.get("web_grounding")
                or config_mod.get(self.cfg, "workbench", "runtime", "web_grounding", default=False)
            )
        )
        explanation = explain_route(
            route=str(resolution.route or request.route or "auto"),
            reason=str(resolution.reason or ""),
            data_boundary=data_boundary,
            mode=str(request.mode or "build"),
            web_grounding=web_grounding,
            target_provider=str(chat_spec.get("provider") or "ollama"),
            cross_provider_transfer=False if data_boundary == "local" else None,
        )
        return explanation, format_route_banner(explanation)

    def start(self, request: RunRequest | dict[str, Any], *, own_tree: bool = False) -> dict[str, Any]:
        """`own_tree`: the owner is here, so a new conversation may get a worktree of its own."""
        facade = _runtime_mod()
        seats_mod = getattr(facade, "seats", seats)
        smod = getattr(facade, "sprint_mod", sprint_mod)

        if not isinstance(request, RunRequest):
            request = RunRequest.from_body(request)
        try:
            workspace = Path(request.workspace).expanduser().resolve(strict=True)
        except OSError as exc:
            raise WorkbenchError(
                400,
                "invalid_workspace",
                f"workspace is not available: {request.workspace}: {exc}",
            ) from exc
        if not workspace.is_dir():
            raise WorkbenchError(
                400, "invalid_workspace", "workspace must be a directory"
            )
        self._require_sandbox(request.mode)
        self._allow_until(request)
        agreed_plan = self._agreed_plan(request, workspace)
        # Read the session's history and record a private decision under one lock, so two
        # starts racing on the same session cannot split private and hosted.
        with self._lock:
            earlier = self.store.runs_for_session(request.session_id)
            session_private = request.session_id in self._private_sessions or any(
                (row.get("budget") or {}).get("private")
                or seats_mod.sensitive(self.cfg, str(row.get("prompt") or ""))
                for row in earlier
            )
            resolution = seats_mod.resolve(
                self.cfg,
                route=request.route,
                prompt=request.prompt,
                project_private=bool(
                    config_mod.get(self.cfg, "seats", "project_private", default=False)
                ),
                session_private=session_private,
                image_hint=False,
                mode=request.mode,
                allowed_providers=request.providers,
            )
            if resolution.private and request.session_id:
                self._private_sessions.add(request.session_id)
        section = config_mod.get(self.cfg, "workbench", "runtime", default={}) or {}
        chat_spec = dict(resolution.chat_spec)

        def hosted(spec: dict[str, Any]) -> bool:
            return _is_hosted(effective_spec(self.cfg, {**section, **spec}), section)

        # The owner can aim the run at one model; the pin replaces the seat's
        # choice and is checked against the same private/hosted rules.
        effective = _effective_model(request)
        if effective:
            # If *effective* looks like ``provider:model`` but the prefix is not
            # a known provider, treat it as a bare model name and resolve it
            # against the config's chat_providers so catalogue.pin gets a proper
            # ``provider:model`` id.
            _known = {"ollama", "openai", "anthropic"}
            if ":" in effective:
                prefix, _, _rest = effective.partition(":")
                if prefix.strip().lower() not in _known:
                    effective = effective  # keep the full string as bare model
            if ":" not in effective or effective.partition(":")[0].strip().lower() not in _known:
                seat_section = config_mod.get(self.cfg, "seats", default={}) or {}
                providers = seat_section.get("chat_providers") or {}
                for _key, spec in providers.items():
                    if not isinstance(spec, dict):
                        continue
                    if str(spec.get("model") or "").strip() == effective:
                        provider_name = str(spec.get("provider") or "ollama").strip().lower()
                        effective = f"{provider_name}:{effective}"
                        break
            pinned = catalogue.pin(self.cfg, effective)
            if pinned is None:
                raise WorkbenchError(
                    400, "unknown_model", "That model is not one Faraday can use."
                )
            if resolution.private and hosted(pinned):
                raise WorkbenchError(
                    400,
                    "private_hosted_refused",
                    "a private run needs a model on this computer",
                )
            if hosted(pinned) and not resolve_api_key(
                self.cfg, str(pinned.get("api_key_env") or "")
            ):
                raise WorkbenchError(
                    400,
                    "model_unavailable",
                    "that model needs an API key this install does not have",
                )
            resolution = replace(
                resolution,
                chat_spec=pinned,
                seat="pinned",
                reason=f"pinned to {effective}",
            )
            chat_spec = pinned
        explanation, banner = self._build_route_explanation(resolution, request, chat_spec, hosted)
        if request.providers:
            chosen = catalogue.provider_of(self.cfg, chat_spec)
            if chosen not in request.providers:
                raise WorkbenchError(
                    400,
                    "provider_off",
                    f"{chosen} is switched off for this project; switch it on or pick a model",
                )
        fallbacks = [
            spec for spec in (chat_spec.get("fallbacks") or [])
            if isinstance(spec, dict)
            and (not resolution.private or not hosted(spec))
            and (
                not request.providers
                or catalogue.provider_of(self.cfg, spec) in request.providers
            )
        ]
        chat_spec["fallbacks"] = fallbacks
        if resolution.private and hosted(chat_spec):
            raise WorkbenchError(
                400, "private_hosted_refused",
                "a private run needs a loopback chat model; the resolved seat is hosted",
            )
        # Only a configured seat can skip the GPU: with no seats config the run behaves as before.
        hosted_only = bool(resolution.seat) and hosted(chat_spec) and not any(
            not hosted(spec) for spec in fallbacks
        )
        passed_over: list[str] = []
        if resolution.private:
            chat_spec["allow_hosted"] = False
        model_cfg = dict(self.cfg)
        model_cfg["workbench"] = {**(self.cfg.get("workbench") or {}), "runtime": chat_spec}
        project = workspace
        continuing = any(row.get("worktree") for row in earlier)
        wants_tree = self._wants_tree(request, project, earlier, own_tree)
        new_id = "" if request.session_id else session_mod.new_session_id()
        tree: convtree.Tree | None = None
        tree_note = ""
        key = str(convtree.place(project, request.session_id or new_id)) if wants_tree else str(workspace)
        with self._lock:
            if key in self._workspaces:
                raise WorkbenchError(
                    409, "workspace_busy", "a run already owns this workspace"
                )
            if hosted_only:
                budget = {
                    "day": budget_mod.local_day(self.cfg),
                    "minutes": 0,
                    "cap": 0,
                    "remaining": 0,
                    "allowed": True,
                    "reason": "hosted-only seat: no GPU lease or preflight",
                    "gated": False,
                    "sample": {},
                    "checked_at": _now(),
                }
                why = ""
            else:
                allowed, why, budget = self._preflight_budget()
                if (
                    (not allowed or self._gpu_token)
                    and not resolution.private
                    and not request.model
                    and bool(resolution.seat)
                ):
                    off_res = seats_mod.resolve(
                        self.cfg,
                        route=request.route,
                        prompt=request.prompt,
                        project_private=bool(
                            config_mod.get(self.cfg, "seats", "project_private", default=False)
                        ),
                        session_private=session_private,
                        image_hint=False,
                        mode=request.mode,
                        only_off_gpu=True,
                        allowed_providers=request.providers,
                    )
                    if off_res.seat and hosted(off_res.chat_spec):
                        passed_over = _passed_over_local(
                            [chat_spec, *fallbacks], hosted, why, budget
                        )
                        resolution = off_res
                        chat_spec = dict(off_res.chat_spec)
                        chat_spec["fallbacks"] = [
                            s for s in (chat_spec.get("fallbacks") or [])
                            if isinstance(s, dict) and hosted(s)
                        ]
                        model_cfg = dict(self.cfg)
                        model_cfg["workbench"] = {**(self.cfg.get("workbench") or {}), "runtime": chat_spec}
                        hosted_only = True
                        original_why = why or "another run holds the local GPU lease"
                        why = ""
                        budget = {
                            **budget,
                            "allowed": True,
                            "gated": False,
                            "reason": f"off-GPU failover ({original_why}); using {chat_spec.get('model')}",
                        }
                        explanation, banner = self._build_route_explanation(
                            resolution, request, chat_spec, hosted
                        )
                if not hosted_only and self._gpu_token and budget.get("allowed", True):
                    raise WorkbenchError(
                        409, "gpu_busy", "another workbench run owns the GPU lease"
                    )
            budget.update(
                route=resolution.route,
                seat=resolution.seat,
                private=resolution.private,
                route_explanation=explanation.to_dict(),
                route_banner=banner,
            )
            if budget.get("allowed", True):
                self._workspaces.add(key)
                # Reserve the GPU slot while still holding the lock, so a second start
                # cannot pass the check above before this one has its lease.
                if not hosted_only:
                    self._gpu_token = _PENDING_LEASE
        if not budget.get("allowed", True):
            return self._refused_start(request, workspace, why, budget, resolution)
        lease_token = ""
        lease_pending = False
        try:
            if not hosted_only:
                try:
                    lease = smod.acquire(
                        self._gpu_lease_path,
                        smod.INTERACTIVE,
                        pid=os.getpid(),
                        ttl_s=max(
                            300.0,
                            self.limits(request.mode)[1] + self.approval_timeout_s + 60.0,
                        ),
                        interactive=True,
                        front=own_tree,
                        after_front=not own_tree,
                    )
                except OSError as exc:
                    raise WorkbenchError(
                        503, "gpu_unavailable", f"could not take the GPU lease: {exc}"
                    ) from exc
                if not lease.get("ok") and not own_tree:
                    # The owner's run has the GPU. This one starts and waits its turn before its first call.
                    lease = {"ok": True, "token": uuid.uuid4().hex}
                    lease_pending = True
                lease_token = str(lease.get("token") or "")
                if not lease.get("ok") or not lease_token:
                    raise WorkbenchError(
                        409, "gpu_busy", str(lease.get("reason") or "GPU lease unavailable")
                    )
                with self._lock:
                    self._gpu_token = lease_token
            try:
                model = self.model_factory(model_cfg, request.agent)
            except ModelError:
                raise
            except Exception as exc:
                raise ModelError(f"{type(exc).__name__}: {exc}") from exc
            if model is None:
                raise ModelError("model factory returned no model")
            if wants_tree:
                try:
                    tree = convtree.open(
                        project, request.session_id or new_id,
                        from_commit=request.worktree == "commit" or copy_review_mod.guarded(self.cfg, project),
                    )
                    workspace = tree.path
                except convtree.Unavailable as exc:
                    if continuing or copy_review_mod.guarded(self.cfg, project):
                        raise WorkbenchError(
                            409, "worktree_unavailable",
                            f"this project is guarded and works only in its own copy, which cannot be used: {exc}"
                            if not continuing else
                            f"this conversation works in its own copy of the project, which cannot be used: {exc}",
                        ) from exc
                    if request.worktree == "ask" and isinstance(exc, convtree.Uncommitted):
                        raise WorkbenchError(409, "worktree_choice", str(exc)) from exc
                    tree_note = f"working in the project folder itself: {exc}"
                    with self._lock:
                        if str(project) in self._workspaces:
                            raise WorkbenchError(
                                409, "workspace_busy", "a run already owns this workspace"
                            ) from exc
                        self._workspaces.discard(key)
                        key = str(project)
                        self._workspaces.add(key)
            record, session_id = self._session(request, project, new_id, sessions_dir=(sessions_dir := paths.sessions_dir()))
            run_id = f"run-{uuid.uuid4().hex[:12]}"
            self.store.create_run(
                run_id,
                session_id=session_id,
                workspace=str(project),
                agent=request.agent,
                mode=request.mode,
                perms=request.perms,
                prompt=request.prompt,
                status="running",
                owner_pid=os.getpid(),
                budget=budget,
                worktree=str(tree.path) if tree else "",
            )
        except Exception as exc:
            with self._lock:
                self._workspaces.discard(key)
                if self._gpu_token == _PENDING_LEASE:
                    self._gpu_token = None
            self._release_lease(lease_token)
            if isinstance(exc, WorkbenchError):
                raise
            if isinstance(exc, ModelError):
                raise WorkbenchError(503, "model_unavailable", str(exc)) from exc
            if isinstance(exc, session_mod.SessionError | StoreError | OSError):
                raise WorkbenchError(400, "invalid_run", str(exc)) from exc
            raise WorkbenchError(500, "start_failed", f"{type(exc).__name__}: {exc}") from exc
        try:
            control = _Control(
                request,
                run_id,
                workspace,
                session_id,
                record,
                model,
                lease_token,
                budget=budget,
                budget_start_minutes=float(budget.get("minutes") or 0.0),
                resolution=resolution,
                hosted_only=hosted_only,
                passed_over=passed_over,
                model_name=str(chat_spec.get("model") or getattr(model, "model", "") or ""),
                front=own_tree,
                lease_pending=lease_pending,
                project=project if tree else None, sessions_dir=sessions_dir,
                check=until_mod.Check(request.until, workspace) if request.until else None,
            )
            control.sandbox, control.sandbox_note = self.sandbox_state(request.mode)
            control.planned = agreed_plan
            with self._lock:
                self._controls[run_id] = control
            if hasattr(model, "on_fallback"):
                # A provider switch is visible on the run: the owner should know
                # when another model (possibly a hosted one) took over.
                def model_fallback(info: dict[str, Any], rid: str = run_id) -> None:
                    control.screen_disabled_reason = (
                        "The model provider changed during the run; screen tools are disabled."
                    )
                    if control.screen_state is not None:
                        control.screen_state.disabled_reason = control.screen_disabled_reason
                    self.bus.publish(rid, "run.model_fallback", info)

                model.on_fallback = model_fallback
            self.bus.publish(
                run_id,
                "run.started",
                {
                    "run_id": run_id,
                    "session_id": session_id,
                    "workspace": str(project),
                    "worktree": str(tree.path) if tree else "",
                    "worktree_note": tree_note,
                    "agent": request.agent,
                    "mode": request.mode,
                    "perms": request.perms,
                    "parent_run_id": request.parent_run_id,
                    "prompt": request.prompt[:4000],
                    "route": resolution.route,
                    "seat": resolution.seat,
                    "provider": str(chat_spec.get("provider") or "ollama"),
                    "model": str(chat_spec.get("model") or getattr(model, "model", "")),
                    "reason": resolution.reason,
                    "private": resolution.private,
                    "route_explanation": explanation.to_dict(),
                    "route_banner": banner,
                    "budget": budget,
                    "sandbox": control.sandbox,
                    "sandbox_note": control.sandbox_note,
                    "gpu_note": (
                        ""
                        if hosted_only or budget.get("gated", True)
                        else "This computer gives no temperature reading, so Faraday cannot pause a local "
                        "model when it gets hot. Keep an eye on the fans."
                    ),
                },
            )
            thread = threading.Thread(
                target=self._worker,
                args=(control,),
                name=f"workbench-{run_id}",
                daemon=True,
            )
            control.thread = thread
            thread.start()
        except Exception as exc:
            with self._lock:
                self._controls.pop(run_id, None)
                self._workspaces.discard(key)
            self._release_lease(lease_token)
            with contextlib.suppress(Exception):
                self.store.set_outcome(run_id, "failed", reason=f"start_failed: {exc}", budget=budget)
            raise WorkbenchError(500, "start_failed", f"{type(exc).__name__}: {exc}") from exc
        return {
            "ok": True,
            "run_id": run_id,
            "session_id": session_id,
            "run": self.store.run(run_id) or {},
            "route_explanation": explanation.to_dict(),
            "route_banner": banner,
        }

    def _preflight_budget(self) -> tuple[bool, str, dict[str, Any]]:
        """Use the daemon's own start gate, not a workbench-specific copy."""
        reading = self.gpu_sampler()
        day = budget_mod.local_day(self.cfg)
        state = budget_mod.load_state(self.cfg, path=self._budget_path)
        spent = budget_mod.spent_minutes(state, day)
        cap = budget_mod.base_cap(self.cfg) + budget_mod.extra_minutes(state, day)
        allowed, why = budget_mod.may_spend_gpu(
            self.cfg, reading, state=state, day=day, cap=cap
        )
        if not reading.measured and not getattr(reading, "driver_present", False):
            # No GPU driver at all (a Mac, an AMD or CPU-only machine): there is nothing to
            # gate on, so the run starts with a note. A driver that is installed but silent
            # still refuses, because that card could be hot.
            spent_ok = spent < cap
            allowed, why = spent_ok, "" if spent_ok else f"{spent:.0f} of {cap:.0f} minutes already spent today"
        budget = {
            "day": day,
            "minutes": spent,
            "cap": cap,
            "remaining": round(max(0.0, cap - spent), 2),
            "allowed": allowed,
            "reason": why,
            "gated": bool(reading.measured),
            "sample": reading.as_dict(),
            "checked_at": _now(),
        }
        if not allowed:
            start_below = float(
                config_mod.get(
                    self.cfg,
                    "daemon",
                    "gpu_start_below_c",
                    default=budget_mod.DEFAULT_START_BELOW_C,
                )
            )
            if (
                reading.measured
                and (reading.temp_c is None or reading.temp_c < start_below)
                and spent >= cap
                and not state.get("unreadable")
            ):
                step = budget_mod.extend_step(self.cfg)
                why += ". Extend today with `faraday gpu extend`."
                budget["reason"] = why
                budget["extend"] = {
                    "minutes": step,
                    "command": "faraday gpu extend",
                    "route": "/v1/gpu/extend",
                }
            return False, why, budget
        abort_c = float(config_mod.get(self.cfg, "daemon", "gpu_abort_c", default=78.0))
        if reading.temp_c is not None and reading.temp_c >= abort_c:
            why = f"gpu at {reading.temp_c:.0f}C is at or above the {abort_c:.0f}C abort ceiling"
            budget["allowed"] = False
            budget["reason"] = why
            return False, why, budget
        return True, "", budget

    def _refused_start(
        self,
        request: RunRequest,
        workspace: Path,
        why: str,
        budget: dict[str, Any],
        resolution: Any = None,
    ) -> dict[str, Any]:
        """Record a refused start as a failed run, with the daemon's reason."""
        try:
            record, session_id = self._session(request, workspace)
            record = dict(record)
            transcript = list(record.get("transcript") or [])
            transcript.append({"role": "assistant", "content": f"Run refused: {why}"})
            record["transcript"] = transcript
            record["updated_at"] = _now()
            session_mod.save_session(record, directory=paths.sessions_dir())
        except (OSError, session_mod.SessionError) as exc:
            raise WorkbenchError(400, "invalid_run", str(exc)) from exc
        run_id = f"run-{uuid.uuid4().hex[:12]}"
        try:
            self.store.create_run(
                run_id,
                session_id=session_id,
                workspace=str(workspace),
                agent=request.agent,
                mode=request.mode,
                perms=request.perms,
                prompt=request.prompt,
                status="failed",
                owner_pid=os.getpid(),
                reason=why,
                budget=budget,
            )
        except (OSError, StoreError) as exc:
            raise WorkbenchError(400, "invalid_run", str(exc)) from exc
        eye_publish.report(f"run:{run_id}", "alert")
        with contextlib.suppress(StoreError):
            self.bus.publish(
                run_id,
                "run.failed",
                {
                    "status": "failed",
                    "reason": why,
                    "text": f"Run refused: {why}",
                    "budget": budget,
                },
            )
        response = {
            "ok": True,
            "run_id": run_id,
            "session_id": session_id,
            "run": self.store.run(run_id) or {},
        }
        if "extend" in budget:
            response["extend"] = budget["extend"]
        return response

    def _session(
        self, request: RunRequest, workspace: Path, new_id: str = "", *, sessions_dir: Path | None = None
    ) -> tuple[dict[str, Any], str]:
        if request.session_id:
            record = session_mod.load_session(request.session_id, directory=sessions_dir or paths.sessions_dir())
        else:
            record = {
                "id": new_id or session_mod.new_session_id(),
                "cwd": str(workspace),
                "created_at": _now(),
                "transcript": [],
            }
        record = dict(record)
        record["cwd"] = str(workspace)
        record["updated_at"] = _now()
        record["mode"] = request.mode
        record["perms"] = request.perms
        transcript = list(record.get("transcript") or [])
        transcript.append({"role": "user", "content": request.prompt})
        record["transcript"] = transcript
        session_mod.save_session(record, directory=sessions_dir or paths.sessions_dir())
        return record, str(record["id"])

"""Sprint execution, transient systemd-run supervision and daemon scheduler hook."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import autonomy as autonomy_mod
from . import budget as budget_mod
from . import config as config_mod
from . import eye_publish
from . import goals as goals_mod
from . import initiative as initiative_mod
from . import needs_owner as needs_owner_mod
from . import telemetry as telemetry_mod
from . import work_queue as queue_mod
from .sprint_context import (
    DEFAULT_WALL_MINUTES,
    SprintContext,
    _atomic_json,
    checkpoint_path,
    commit_worktree,
    create_worktree,
    prune_worktrees,
    sprint_budget,
    transient_command,
    unload_model,
    write_heartbeat,
)
from .sprint_lease import SprintAborted, acquire, lease_path, presence, release
from .sprint_planner import (
    _SprintMonitor,
    _dispatch_planner,
    _dispatch_runner,
    clear_skip,
    journal,
    planning_cooldown_s,
    planning_enabled,
    skip_requested,
    sprint_cooldown_s,
    stop_requested,
)

# Words in a blocked run's reason that mean a guard stopped it, which the eye
# shows as alert; any other failure is concerned.
_ALERT_WORDS = ("thermal", "budget", "gpu minutes", "at or above", "allowlist", "sandbox", "policy")
# An owner or an interactive session stopped the run: not a failure at all.
_OWNER_STOPS = ("preempted", "skipped", "stopped")

_IN_FLIGHT: dict[str, threading.Thread] = {}
_IN_FLIGHT_LOCK = threading.Lock()


def _sprint_mod() -> Any:
    return sys.modules.get("faraday_ops.sprint")


def _eye_outcome(kind: str, why: str, stop: str, *, refused: bool, committed: bool) -> str:
    """The daemon's mood for a sprint that ran: pleased, concerned or alert."""
    if stop in _OWNER_STOPS:
        return "idle"
    if stop or refused or any(word in why.lower() for word in _ALERT_WORDS):
        return "alert"  # a budget abort, a sandbox refusal or a hot card
    if kind == "blocked" or (kind == "branch" and not committed):
        return "concerned"
    return "pleased"


def run_sprint(
    cfg: dict[str, Any],
    job: dict[str, Any],
    *,
    dispatch: Callable[[dict[str, Any], dict[str, Any], SprintContext], dict[str, Any]] | None = None,
    now: datetime | None = None,
    journal_path_override: str | os.PathLike[str] | None = None,
    run_path_override: str | os.PathLike[str] | None = None,
    checkpoint_override: str | os.PathLike[str] | None = None,
    presence_check: Callable[..., dict[str, Any]] | None = None,
    sample: budget_mod.GpuSample | None = None,
    sample_seconds: float | None = None,
    sampler: Callable[[], budget_mod.GpuSample] | None = None,
    record_sample: Callable[..., dict[str, Any]] | None = None,
    monitor: bool | None = None,
    unload: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run one job under every guard, and always leave a record."""
    facade = _sprint_mod()
    bmod = getattr(facade, "budget_mod", budget_mod)
    acquire_fn = getattr(facade, "acquire", acquire)
    release_fn = getattr(facade, "release", release)
    presence_fn = getattr(facade, "presence", presence)
    heartbeat_fn = getattr(facade, "write_heartbeat", write_heartbeat)
    unload_fn = getattr(facade, "unload_model", unload_model)
    lease_path_fn = getattr(facade, "lease_path", lease_path)

    moment = now or datetime.now(UTC)
    run_id = moment.strftime("%Y%m%d-%H%M%S")
    owner = f"sprint:{run_id}"
    budget = sprint_budget(cfg)
    ctx = SprintContext(cfg=cfg, run_id=run_id, budget=budget)
    outcome: str = "blocked"
    reason = ""
    detail = ""
    branch = ""
    commit = ""
    tokens = 0
    started_at = moment.isoformat()
    working = False  # the eye has been told this sprint is working
    eye_final = ""
    interval = float(
        sample_seconds
        if sample_seconds is not None
        else config_mod.get(
            cfg, "daemon", "sprint", "gpu_sample_s", default=bmod.SAMPLE_SECONDS
        )
    )
    watch = (
        _SprintMonitor(
            cfg=cfg,
            ctx=ctx,
            job=job,
            run_path=Path(run_path_override) if run_path_override else telemetry_mod.run_path(cfg),
            interval=max(0.01, interval),
            sampler=sampler or bmod.sample_gpu,
            record=record_sample or bmod.record_sample,
            started_at=started_at,
        )
        if ((sample is None) if monitor is None else bool(monitor))
        else None
    )

    def finish(
        kind: str,
        why: str,
        *,
        text: str = "",
        files: list[str] | None = None,
        owner_item: bool = True,
        stop: str = "",
    ) -> dict[str, Any]:
        nonlocal outcome, reason, detail, branch, commit, eye_final
        refused = False
        if watch is not None:
            watch.stop()
        outcome, reason = kind, why
        detail = text
        owner_id = ""
        if kind == "needs_owner" and owner_item:
            try:
                queued = needs_owner_mod.record(
                    cfg,
                    title=f"Proposal: {job.get('title') or job.get('id') or 'sprint'}",
                    detail=text or why,
                    kind="sprint_proposal",
                    source=str(job.get("id") or ""),
                )
                owner_id = str((queued.get("item") or {}).get("id") or "")
            except OSError:
                # A full disk must not turn a completed sprint into a crash. The
                # journal still records the outcome; the owner item is missing.
                owner_id = ""
        if files:
            # A worktree is gigabytes and dependency caches are worse. Retention
            # runs before creation, so the daemon cannot fill the disk by sprinting.
            prune_worktrees(cfg)
            created = create_worktree(cfg, run_id)
            if created["ok"]:
                committed = commit_worktree(
                    cfg,
                    created["path"],
                    files,
                    title=str(job.get("title") or job.get("id") or "sprint"),
                    run_id=run_id,
                )
                commit = str(committed.get("commit") or "")
                branch = created["branch"] if committed.get("ok") else ""
                refused = bool(committed.get("refused"))
        if working:
            eye_final = _eye_outcome(kind, why, stop, refused=refused, committed=bool(commit))
        record = {
            "at": (now or datetime.now(UTC)).isoformat(),
            "sprint": run_id,
            "job": job.get("id"),
            "kind": job.get("kind"),
            "outcome": kind,
            "ok": kind != "blocked",
            "reason": why,
            "branch": branch,
            "commit": commit,
            "task_title": job.get("title"),
            "goal": job.get("goal"),
            "owner_item": owner_id or None,
            "tokens": tokens,
            "budget": ctx.snapshot(),
        }
        journal(cfg, record, path=journal_path_override)
        target = Path(run_path_override) if run_path_override else telemetry_mod.run_path(cfg)
        _atomic_json(
            target,
            {
                "status": kind,
                "sprint_id": run_id,
                "task_title": job.get("title"),
                "why_chosen": job.get("eligibility") or job.get("goal") or "hygiene",
                "branch": branch,
                "step": ctx.step_label,
                "started_at": started_at,
                "finished_at": datetime.now(UTC).isoformat(),
                "heartbeat_at": datetime.now(UTC).isoformat(),
                "artifacts": [],
                "budget": ctx.snapshot(),
            },
        )
        return {
            "ok": kind != "blocked",
            "run_id": run_id,
            "outcome": kind,
            "reason": why,
            "detail": detail,
            "branch": branch,
            "commit": commit,
            "owner_item": owner_id or None,
            "tokens": tokens,
            "budget": ctx.snapshot(),
        }

    # 1. Is this allowed to run at all?
    goals_file = goals_mod.load(cfg)
    verdict = goals_mod.eligibility(job, goals_file)
    if not verdict["eligible"]:
        return finish("blocked", f"not eligible: {verdict['reason']}")
    if stop_requested(cfg):
        return finish("blocked", "the STOP file is present")
    if skip_requested(cfg):
        clear_skip(cfg)
        return finish("blocked", "an owner asked to skip the sprint")
    if job.get("kind") == "planning_round":
        # Planning has its own switch. A fresh clone must not spend the card
        # because the daemon was enabled, but an empty action list is exactly
        # the case the owner asked a bounded thinking round to handle.
        if not planning_enabled(cfg):
            return finish("blocked", "daemon.planning_enabled is false")
    elif not config_mod.get(cfg, "daemon", "sprints_enabled", default=False):
        # The machinery is reachable by `sprint --next` and by the tests, but a
        # fresh clone must not spend the card because a unit was enabled.
        return finish("blocked", "daemon.sprints_enabled is false")

    # 2. Is the machine available?
    probe = (presence_check or presence_fn)(cfg=cfg)
    if probe.get("busy"):
        return finish("blocked", f"desk busy: {probe.get('reason')}")
    reading = sample if sample is not None else bmod.sample_gpu()
    abort_c = float(config_mod.get(cfg, "daemon", "gpu_abort_c", default=78.0))
    hot = reading.temp_c is not None and reading.temp_c >= abort_c
    if hot:
        # A card at the abort ceiling is the eye's thermal alert. Merely warmer
        # than the start ceiling, or a spent budget before any work, is the
        # daemon waiting, not an alarm.
        eye_publish.report("daemon", "alert")
    allowed, why = bmod.may_spend_gpu(cfg, reading)
    if not allowed:
        return finish("blocked", why)
    if hot:
        return finish(
            "blocked",
            f"gpu at {reading.temp_c:.0f}C is at or above the {abort_c:.0f}C abort ceiling",
        )
    start_minutes = bmod.spent_minutes(
        bmod.load_state(cfg), bmod.local_day(cfg)
    )

    # 3. The lease.
    lease_target = lease_path_fn(cfg)
    held = acquire_fn(
        lease_target,
        owner,
        ttl_s=float(config_mod.get(cfg, "daemon", "lease_ttl_s", default=120)),
        now=moment,
    )
    if not held["ok"]:
        return finish("blocked", str(held.get("reason") or "gpu lease is held"))
    lease_token = str(held.get("token") or "")
    ctx.lease_path = lease_target
    ctx.lease_owner = owner
    ctx.lease_ttl_s = float(config_mod.get(cfg, "daemon", "lease_ttl_s", default=120))

    _atomic_json(
        checkpoint_path(cfg, checkpoint_override),
        {
            "run_id": run_id,
            "job": job,
            "outcome": "running",
            "started_at": started_at,
            "step": ctx.step_label,
            "budget": ctx.snapshot(),
        },
    )
    heartbeat_fn(
        cfg, ctx, job=job, started_at=started_at, run_path=run_path_override
    )
    if watch is not None:
        watch.start()
    eye_publish.report("daemon", "working")
    working = True

    worker = dispatch or (
        _dispatch_planner if job.get("kind") == "planning_round" else _dispatch_runner
    )
    try:
        # Inside the guard: a takeover between `acquire` and here is a blocked
        # outcome, not a traceback out of the runner.
        ctx.check()
        result = worker(cfg, job, ctx)
        tokens = int(result.get("tokens") or ctx.tokens or 0)
        kind = str(result.get("outcome") or "needs_owner")
        if kind not in ("needs_owner", "branch", "blocked"):
            kind = "blocked"
        return finish(
            kind,
            str(result.get("reason") or ""),
            text=str(result.get("detail") or ""),
            files=list(result.get("files") or []) if kind == "branch" else None,
            owner_item=bool(result.get("owner_item", True)),
        )
    except SprintAborted as exc:
        _atomic_json(
            checkpoint_path(cfg, checkpoint_override),
            {
                "run_id": run_id,
                "job": job,
                "outcome": exc.kind,
                "reason": exc.reason,
                "started_at": started_at,
                "step": ctx.step_label,
                "budget": ctx.snapshot(),
            },
        )
        if exc.kind == "skipped":
            # The request was for this sprint; left in place it cancels the next.
            clear_skip(cfg)
        return finish("blocked", exc.reason, stop=exc.kind)
    except Exception as exc:  # noqa: BLE001 - a sprint must never crash the daemon
        return finish("blocked", f"{type(exc).__name__}: {exc}")
    finally:
        if watch is not None:
            watch.stop()
        # The unload is the preemption, so it is only ours to perform while we
        # still hold the lease. After an interactive takeover the card belongs to
        # that session; unloading its model would be the bug, not the cleanup.
        still_ours = release_fn(lease_target, owner, token=lease_token)
        if still_ours:
            (unload or unload_fn)(cfg)
        else:
            journal(
                cfg,
                {
                    "at": datetime.now(UTC).isoformat(),
                    "kind": "sprint",
                    "sprint": run_id,
                    "event": "unload_skipped",
                    "reason": "the gpu lease is no longer ours",
                },
                path=journal_path_override,
            )
        final = sample if sample is not None else (sampler or bmod.sample_gpu)()
        record = (record_sample or bmod.record_sample)(cfg, sample=final)
        ctx.gpu_minutes = float(record.get("minutes") or ctx.gpu_minutes)
        # This run's own measured increment, not the day's total, is what the
        # next queue build may use to rank this job. A blocked run before the
        # lease never reaches here and records no cost.
        job_minutes = max(0.0, float(record.get("minutes") or 0.0) - start_minutes)
        bmod.record_job_cost(cfg, str(job.get("id") or ""), job_minutes)
        # pleased and concerned lapse to idle on the board by themselves.
        eye_publish.report("daemon", eye_final or "concerned")


def _planning_job(goals_file: goals_mod.GoalsFile) -> dict[str, Any]:
    """The empty-list job: one bounded round to find the next actions."""
    amod = getattr(_sprint_mod(), "autonomy_mod", autonomy_mod)
    goal = amod.pick_goal(goals_file.goals) or max(
        goals_file.goals, key=lambda item: item.weight
    )
    return {
        "id": "plan:next",
        "kind": "planning_round",
        "class": queue_mod.PREPARE,
        "title": "Deep thinking round: what should Faraday do next?",
        "value": 4.0,
        "age_hours": None,
        "score": 4.0,
        "payload": {"planning": True, "facet": amod.facet_of(goal)},
        "tier": queue_mod.TIER_CAPABILITY,
        "source": "planning",
        "hygiene": "",
        "goal": goal.id,
        "needs_model": True,
        "agent": "architect",
        "task": "design_review",
        "detail": (
            "The deterministic action list is empty. Run one bounded deep-thinking "
            "round over the primary objectives and record at most three concrete "
            "actions. Prefer work Faraday can complete without the owner; anything "
            "else is one proposed decision."
        ),
    }


def candidate_jobs(
    cfg: dict[str, Any], *, now: datetime | None = None, focus: str = ""
) -> dict[str, Any]:
    """The eligible, model-needing top of the queue. Read-only."""
    goals_file = goals_mod.load(cfg)
    # The goals file must reach candidates, or the goal jobs it creates never
    # exist at all and the sprint has nothing of the owner's to work on.
    jobs = queue_mod.candidates(cfg, now=now, goals_file=goals_file)
    annotated = queue_mod.rank_jobs(jobs, goals_file, cfg)
    sprints_on = bool(config_mod.get(cfg, "daemon", "sprints_enabled", default=False))
    # A model job is only runnable when the owner has armed sprints. Otherwise it
    # is visible on the queue but cannot be the reason planning never starts.
    runnable = [
        job
        for job in annotated
        if job["eligible"] and job.get("needs_model") and sprints_on
    ]
    planning: dict[str, Any] | None = None
    if not runnable and planning_enabled(cfg) and goals_file.goals:
        # An empty action list is the only time a model is asked what work should
        # exist. It creates actions; it never re-ranks work that already exists.
        runnable_now = [
            job
            for job in annotated
            if job["eligible"]
            and job["class"] != queue_mod.ACT
            and (not job.get("needs_model") or sprints_on)
        ]
        if (
            not runnable_now
            and not needs_owner_mod.open_items(cfg)
            # Only actions that can still become jobs count. An action whose
            # goal was removed from the goals file must not block planning
            # forever; it is orphaned, not pending work.
            and not initiative_mod.jobs(cfg, goals_file)
        ):
            planning = goals_mod.annotate([_planning_job(goals_file)], goals_file)[0]
            planning["score"] = 4.0
            annotated.append(planning)
            runnable.append(planning)
    runnable.sort(key=lambda job: queue_mod.sort_key(job, focus))
    return {
        "ok": True,
        "goals_mode": goals_file.mode,
        "top": runnable[0] if runnable else None,
        "eligible": sum(1 for job in annotated if job["eligible"]),
        "ineligible": sum(1 for job in annotated if not job["eligible"]),
        "waiting": [job.get("id") for job in annotated if not job["eligible"]][:10],
        "planning": planning is not None,
    }


def run_supervised(
    cfg: dict[str, Any],
    job: dict[str, Any],
    *,
    now: datetime | None = None,
    config_path: str | os.PathLike[str] | None = None,
    launcher: Callable[[list[str], float, Path], dict[str, Any]] | None = None,
    journal_path_override: str | os.PathLike[str] | None = None,
    run_path_override: str | os.PathLike[str] | None = None,
    checkpoint_override: str | os.PathLike[str] | None = None,
    presence_check: Callable[..., dict[str, Any]] | None = None,
    sample: budget_mod.GpuSample | None = None,
    dispatch: Callable[[dict[str, Any], dict[str, Any], SprintContext], dict[str, Any]] | None = None,
    unload: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run a sprint behind a transient unit, or refuse when it cannot be built.

    `daemon.use_systemd_run: false` is the explicit in-process escape hatch. When
    it is true and `systemd-run` is missing, this refuses: falling back silently
    would be the exact failure the plan removed — a run nobody can stop as a tree.
    """
    facade = _sprint_mod()
    run_sprint_fn = getattr(facade, "run_sprint", run_sprint)
    shutil_mod = getattr(facade, "shutil", shutil)

    moment = now or datetime.now(UTC)
    if not config_mod.get(cfg, "daemon", "use_systemd_run", default=True):
        return run_sprint_fn(
            cfg,
            job,
            now=now,
            dispatch=dispatch,
            journal_path_override=journal_path_override,
            run_path_override=run_path_override,
            checkpoint_override=checkpoint_override,
            presence_check=presence_check,
            sample=sample,
            unload=unload,
        )
    if launcher is None and not shutil_mod.which("systemd-run"):
        return _supervised_refusal(
            cfg,
            job,
            "systemd-run is not installed; a supervised sprint refuses rather than "
            "running unsupervised in-process",
            now=moment,
            journal_path_override=journal_path_override,
            run_path_override=run_path_override,
        )

    data = config_mod.data_dir(cfg)
    run_id = moment.strftime("%Y%m%d-%H%M%S")
    # Per run: a second launch (a manual `sprint --next`, or a restarted daemon
    # while the old unit lives on) must not unlink the first one's result.
    job_file = data / f"sprint_job-{run_id}.json"
    result_file = data / f"sprint_result-{run_id}.json"
    _atomic_json(job_file, job)
    with contextlib.suppress(OSError):
        result_file.unlink()
    try:
        return _run_unit(
            cfg,
            job,
            run_id=run_id,
            job_file=job_file,
            result_file=result_file,
            moment=moment,
            launcher=launcher,
            config_path=config_path,
            journal_path_override=journal_path_override,
            run_path_override=run_path_override,
        )
    finally:
        for leftover in (job_file, result_file):
            with contextlib.suppress(OSError):
                leftover.unlink()


def _run_unit(
    cfg: dict[str, Any],
    job: dict[str, Any],
    *,
    run_id: str,
    job_file: Path,
    result_file: Path,
    moment: datetime,
    launcher: Callable[..., dict[str, Any]] | None,
    config_path: str | os.PathLike[str] | None,
    journal_path_override: str | os.PathLike[str] | None,
    run_path_override: str | os.PathLike[str] | None,
) -> dict[str, Any]:
    """Launch the transient unit for one job file and read its result file."""
    unit = f"faraday-sprint-{run_id}"
    argv = [sys.executable, "-m", "faraday_ops"]
    source = str(config_path or cfg.get("_source_path") or "")
    if source and Path(source).is_file():
        argv += ["--config", source]
    argv += ["sprint", "--job-file", str(job_file), "--result", str(result_file)]
    command = transient_command(cfg, argv, unit=unit, env=_unit_env())
    wall_s = (
        float(config_mod.get(cfg, "daemon", "sprint", "max_wall_minutes", default=DEFAULT_WALL_MINUTES))
        * 60.0
        + 180.0
    )
    outcome = (launcher or _launch_unit)(command, wall_s, result_file)

    if not outcome.get("ok") and not result_file.is_file():
        detail = str(outcome.get("stderr") or outcome.get("reason") or "").strip()
        return _supervised_refusal(
            cfg,
            job,
            f"transient unit failed (rc={outcome.get('returncode')}): {detail[:300]}",
            now=moment,
            journal_path_override=journal_path_override,
            run_path_override=run_path_override,
        )
    try:
        parsed = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _supervised_refusal(
            cfg,
            job,
            f"transient unit exited without a readable result: {exc}",
            now=moment,
            journal_path_override=journal_path_override,
            run_path_override=run_path_override,
        )
    if not isinstance(parsed, dict):
        return _supervised_refusal(
            cfg,
            job,
            "transient unit wrote a result that is not an object",
            now=moment,
            journal_path_override=journal_path_override,
            run_path_override=run_path_override,
        )
    return parsed


def _unit_env() -> dict[str, str]:
    """The shell facts a child needs to obey the same gates the parent would."""
    keys = (
        "DISPLAY",
        "XDG_SESSION_ID",
        "FARADAY_DATA_DIR",
        "FARADAY_GOALS_FILE",
        "FARADAY_DB",
        "PATH",
    )
    return {key: os.environ[key] for key in keys if os.environ.get(key)}


def _launch_unit(
    command: list[str], timeout_s: float, result_path: Path
) -> dict[str, Any]:
    """Run `systemd-run --wait --pipe` and hand back its exit status and output."""
    unit = next(
        (part.split("=", 1)[1] for part in command if part.startswith("--unit=")), ""
    )
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout_s, check=False
        )
    except subprocess.TimeoutExpired as exc:
        # The wait timed out; stop the unit, or it would keep running with no
        # parent to read its result. Stopping the unit stops its whole tree.
        if unit:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    ["systemctl", "--user", "stop", unit], timeout=30, check=False
                )
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": f"timeout: {exc}"}
    except OSError as exc:
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": str(exc)}
    return {
        "ok": done.returncode == 0,
        "returncode": done.returncode,
        "stdout": (done.stdout or "")[-2000:],
        "stderr": (done.stderr or "")[-2000:],
    }


def _supervised_refusal(
    cfg: dict[str, Any],
    job: dict[str, Any],
    reason: str,
    *,
    now: datetime,
    journal_path_override: str | os.PathLike[str] | None = None,
    run_path_override: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """A launch that never became a run is still a recorded outcome."""
    run_id = now.strftime("%Y%m%d-%H%M%S")
    journal(
        cfg,
        {
            "at": now.isoformat(),
            "sprint": run_id,
            "job": job.get("id"),
            "kind": job.get("kind"),
            "outcome": "blocked",
            "ok": False,
            "reason": reason,
            "branch": "",
            "commit": "",
            "task_title": job.get("title"),
            "goal": job.get("goal"),
            "tokens": 0,
            "budget": {},
        },
        path=journal_path_override,
    )
    target = Path(run_path_override) if run_path_override else telemetry_mod.run_path(cfg)
    _atomic_json(
        target,
        {
            "status": "blocked",
            "sprint_id": run_id,
            "task_title": job.get("title"),
            "why_chosen": job.get("eligibility") or job.get("goal") or "hygiene",
            "branch": "",
            "step": "launching the transient unit",
            "started_at": now.isoformat(),
            "finished_at": now.isoformat(),
            "heartbeat_at": now.isoformat(),
            "artifacts": [],
            "budget": {},
        },
    )
    return {
        "ok": False,
        "run_id": run_id,
        "outcome": "blocked",
        "reason": reason,
        "detail": "",
        "branch": "",
        "commit": "",
        "tokens": 0,
        "budget": {},
    }


def in_flight() -> list[str]:
    """Sprint threads this process has launched and not yet finished."""
    with _IN_FLIGHT_LOCK:
        return sorted(name for name, thread in _IN_FLIGHT.items() if thread.is_alive())


def _over_budget(
    cfg: dict[str, Any], duration_s: float, outcome: dict[str, Any] | None
) -> bool:
    """Did this run ask for a break? Overrun, or a budget/thermal refusal."""
    limit = float(
        config_mod.get(cfg, "daemon", "sprint", "max_wall_minutes", default=40) or 40
    ) * 60
    detail = " ".join(
        str((outcome or {}).get(key) or "") for key in ("reason", "status", "error")
    ).lower()
    return duration_s > limit or any(
        word in detail for word in ("gpu minutes", "thermal", "budget", "at or above")
    )


def _read_temp(reader: Callable[[], float | None] | None) -> float | None:
    """The card's temperature after a run, so autonomy's "hot" rest can fire."""
    bmod = getattr(_sprint_mod(), "budget_mod", budget_mod)
    try:
        return reader() if reader is not None else bmod.sample_gpu().temp_c
    except Exception:  # noqa: BLE001 - an unmeasured card is not a failed run
        return None


def maybe_run(
    cfg: dict[str, Any],
    state: dict[str, Any],
    *,
    now: datetime | None = None,
    runner: Callable[..., dict[str, Any]] | None = None,
    blocking: bool = True,
    temp_reader: Callable[[], float | None] | None = None,
) -> dict[str, Any]:
    """At most one sprint per cooldown, and never an `act` job.

    `blocking=False` is what the daemon heartbeat uses: `run_supervised` waits on
    `systemd-run --wait`, and waiting inside the loop would freeze pause, STOP and
    liveness for up to the sprint's wall clock. The transient unit is still
    supervised by systemd; only the Python caller returns early.
    """
    facade = _sprint_mod()
    amod = getattr(facade, "autonomy_mod", autonomy_mod)
    cand_fn = getattr(facade, "candidate_jobs", candidate_jobs)
    sup_fn = getattr(facade, "run_supervised", run_supervised)

    moment = now or datetime.now(UTC)
    if not planning_enabled(cfg) and not config_mod.get(
        cfg, "daemon", "sprints_enabled", default=False
    ):
        return {"ran": False, "reason": "daemon.planning_enabled and daemon.sprints_enabled are false"}
    plan = cand_fn(cfg, now=moment, focus=str(state.get("focus") or ""))
    job = plan["top"]
    if not job:
        return {"ran": False, "reason": "no eligible job needs a model", "plan": plan}
    # Quiet hours are the owner's local clock and hold every sprint, not only
    # planning rounds.
    window = amod.quiet_now(cfg, moment)
    if window:
        return {"ran": False, "reason": f"quiet hours {window}", "plan": plan}
    if job.get("kind") == "planning_round":
        rest = amod.gate(cfg, now=moment)
        if not rest["allowed"]:
            return {
                "ran": False,
                "reason": rest["reason"],
                "next_plan_at": rest.get("next_plan_at"),
                "plan": plan,
            }
    cooldown = planning_cooldown_s(cfg) if job.get("kind") == "planning_round" else sprint_cooldown_s(cfg)
    last = telemetry_mod.parse_stamp(state.get("last_sprint_at"))
    if last is not None and (moment - last).total_seconds() < cooldown:
        return {"ran": False, "reason": "planning cooldown" if job.get("kind") == "planning_round" else "sprint cooldown", "plan": plan}
    if blocking:
        started = time.monotonic()
        outcome = (runner or sup_fn)(cfg, job, now=moment)
        elapsed = time.monotonic() - started
        amod.record_run(
            cfg,
            duration_s=elapsed,
            temp_c=_read_temp(temp_reader),
            over_budget=_over_budget(cfg, elapsed, outcome),
            now=datetime.now(UTC),
        )
        return {
            "ran": True,
            "job": job.get("id"),
            "planning": job.get("kind") == "planning_round",
            "outcome": outcome,
        }

    name = f"sprint:{job.get('id')}:{moment.strftime('%Y%m%d-%H%M%S')}"

    def launch() -> None:
        started = time.monotonic()
        outcome: dict[str, Any] | None = None
        try:
            outcome = (runner or sup_fn)(cfg, job, now=moment)
        except Exception as exc:  # noqa: BLE001 - a thread must journal, not vanish
            journal(
                cfg,
                {
                    "at": datetime.now(UTC).isoformat(),
                    "kind": "sprint",
                    "job": job.get("id"),
                    "event": "launch_error",
                    "reason": f"{type(exc).__name__}: {exc}",
                },
            )
        finally:
            elapsed = time.monotonic() - started
            try:
                amod.record_run(
                    cfg,
                    duration_s=elapsed,
                    temp_c=_read_temp(temp_reader),
                    over_budget=_over_budget(cfg, elapsed, outcome),
                    now=datetime.now(UTC),
                )
            except OSError:
                pass
            with _IN_FLIGHT_LOCK:
                _IN_FLIGHT.pop(name, None)

    with _IN_FLIGHT_LOCK:
        if any(thread.is_alive() for thread in _IN_FLIGHT.values()):
            return {"ran": False, "reason": "a sprint is already in flight"}
        thread = threading.Thread(target=launch, name=name, daemon=True)
        _IN_FLIGHT[name] = thread
        thread.start()
    return {
        "ran": True,
        "job": job.get("id"),
        "planning": job.get("kind") == "planning_round",
        "launched": True,
        "unit": name,
    }

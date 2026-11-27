"""The weekly heavy pass: once per seven days, with the card to itself.

Everything expensive lives here and nowhere else: the frozen benchmark, shadow
replay over archived trajectories, and `SKILL.md` synthesis. It is the only job
allowed to claim a GPU-exclusive lease for a long window, and it refuses to run
more than once a week — the RTX 4070 Ti Super is a workstation card, not a
24/7 training node.

Three guards, in order:

1. **Once per window.** The completion stamp in `~/.faraday/state/weekly_heavy.json`
   is the only thing that matters; a crash mid-pass leaves no stamp, so the next
   attempt is allowed and the journal says why.
2. **A baseline or nothing.** Tier-3 changes are scored against the frozen
   benchmark. With no saved run there is nothing to compare, so a pass that would
   change skills refuses instead of measuring against a memory.
3. **The lease is released and the model unloaded on every exit**, success,
   failure or abort. `finally` is the mechanism; a stopped unit stops its tree.
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import benchmark as benchmark_mod
from . import config as config_mod
from . import gpu as gpu_mod
from . import journal as journal_mod
from . import paths, rails
from . import router as router_mod
from . import sprint as sprint_mod

STATE_NAME = "weekly_heavy.json"
DEFAULT_MIN_DAYS = 7.0
DEFAULT_BUDGET_MINUTES = 40.0
TRAJECTORY_SUFFIX = ".jsonl"


class WeeklyError(RuntimeError):
    """The pass cannot start as configured."""


def state_path(path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else paths.state_file(STATE_NAME)


def settings(cfg: dict[str, Any]) -> dict[str, Any]:
    node = config_mod.get(cfg, "weekly_heavy", default={}) or {}
    if not isinstance(node, dict):
        raise WeeklyError("weekly_heavy must be a mapping")
    return node


def load_state(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    try:
        payload = json.loads(state_path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_state(payload: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    target = state_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, target)
    return target


def _stamp(payload: dict[str, Any]) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(payload.get("completed_at") or ""))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def due(cfg: dict[str, Any], *, now: datetime | None = None, path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    moment = now or datetime.now(UTC)
    options = settings(cfg)
    min_days = float(options.get("min_days_between", DEFAULT_MIN_DAYS))
    last = _stamp(load_state(path))
    if last is None:
        return {"due": True, "reason": "no completed pass on record", "last": None, "min_days": min_days}
    elapsed = moment - last
    window = timedelta(days=min_days)
    if elapsed < window:
        remaining = window - elapsed
        return {
            "due": False,
            "reason": (
                f"the weekly pass ran {elapsed.total_seconds() / 3600:.1f}h ago; "
                f"next in {remaining.total_seconds() / 3600:.1f}h"
            ),
            "last": last.isoformat(),
            "min_days": min_days,
            "next_at": (last + window).isoformat(),
        }
    return {"due": True, "reason": "outside the minimum window", "last": last.isoformat(), "min_days": min_days}


def baseline_dir(cfg: dict[str, Any]) -> Path:
    configured = config_mod.get(cfg, "benchmark", "runs_dir", default="benchmark") or "benchmark"
    target = Path(str(configured))
    return target if target.is_absolute() else config_mod.data_dir(cfg) / target


def baseline(cfg: dict[str, Any]) -> dict[str, Any]:
    directory = baseline_dir(cfg)
    runs = sorted(directory.glob("run-*.json")) if directory.is_dir() else []
    if not runs:
        return {
            "ok": False,
            "runs": [],
            "reason": "no benchmark baseline; run `python -m faraday_ops benchmark --run` once",
            "path": str(directory),
        }
    return {"ok": True, "runs": [str(path) for path in runs], "latest": str(runs[-1])}


def trajectories(cfg: dict[str, Any]) -> dict[str, Any]:
    configured = str(
        config_mod.get(cfg, "daemon", "trajectories_dir", default="") or ""
    ).strip()
    if configured:
        root = Path(configured).expanduser()
        if not root.is_absolute():
            root = config_mod.REPO_ROOT / root
    else:
        root = config_mod.data_dir(cfg) / "trajectories"
    files = sorted(root.glob(f"*{TRAJECTORY_SUFFIX}")) if root.is_dir() else []
    return {"ok": True, "path": str(root), "files": len(files), "latest": str(files[-1]) if files else ""}


def shadow(cfg: dict[str, Any], *, need: tuple[str, ...] = ()) -> dict[str, Any]:
    """What a replay would use, with no model call and no quota spent."""
    plan = router_mod.plan(cfg, need=need)
    return {
        "ok": bool(plan["order"]),
        "order": plan["order"],
        "skipped": plan["skipped"],
        "trajectories": trajectories(cfg),
        "dry_run": True,
    }


def _journal(cfg: dict[str, Any], record: dict[str, Any]) -> None:
    journal_mod.append(cfg, record)


def run(
    cfg: dict[str, Any],
    *,
    dry_run: bool = False,
    force: bool = False,
    live: bool = False,
    now: datetime | None = None,
    bench_runner: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    skill_runner: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    state_file: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """One pass, or a refusal that names the reason."""
    moment = now or datetime.now(UTC)
    options = settings(cfg)
    if not bool(options.get("enabled", True)):
        return {"ok": False, "reason": "weekly_heavy.enabled is false"}
    window = due(cfg, now=moment, path=state_file)
    if not window["due"] and not force:
        return {"ok": False, "reason": window["reason"], "window": window}
    base = baseline(cfg)
    if dry_run:
        # An inspection reports a missing baseline; it does not fail because of
        # one. Only a pass that would spend the card is gated on having a score.
        return {
            "ok": True,
            "dry_run": True,
            "window": window,
            "baseline": base,
            "shadow": shadow(cfg),
            "skill_runner": bool(skill_runner),
            "bench_runner": bool(bench_runner) or live,
        }
    # A `--live` pass is the one way to create the first baseline: the benchmark
    # runs and is saved. Only skill changes need an *earlier* run to compare to.
    if not base["ok"] and bench_runner is None and not live:
        return {"ok": False, "reason": base["reason"], "baseline": base}
    if bench_runner is None and not live:
        # A pass that has no way to score itself must not evict the owner's
        # resident model just to discover that. Refuse before the lease.
        return {
            "ok": False,
            "reason": "no benchmark runner injected and --live not set; refusing to take the card",
            "window": window,
            "baseline": base,
        }

    lease_path = sprint_mod.lease_path(cfg)
    budget_minutes = float(options.get("budget_minutes", DEFAULT_BUDGET_MINUTES))
    need = options.get("need_mb")
    try:
        # The plan's one VRAM owner: preflight the card, unload residents only
        # under the guard, and restore only what was resident before the pass.
        held = gpu_mod.acquire(
            cfg,
            "weekly",
            need_mb=float(need) if need is not None else None,
            lease_file=lease_path,
            ttl_s=budget_minutes * 60.0,
        )
    except gpu_mod.GpuError as exc:
        return {"ok": False, "reason": str(exc), "window": window, "baseline": base}
    steps: list[dict[str, Any]] = []
    ok = False
    try:
        if bench_runner is not None:
            benchmark = bench_runner({"baseline": base})
        elif live:
            frozen = benchmark_mod.load_tasks(benchmark_mod.tasks_path(cfg))
            benchmark = benchmark_mod.run(cfg, tasks=frozen)
            benchmark["saved"] = str(benchmark_mod.save(cfg, benchmark))
        else:
            benchmark = {
                "ok": False,
                "reason": "no baseline run injected and --live not set; refusing to score from memory",
            }
        steps.append({"step": "benchmark", "result": benchmark})

        replay = shadow(cfg)
        steps.append({"step": "shadow", "result": replay})

        compare_skills = skill_runner is not None and (
            bool(base["ok"]) or bench_runner is not None
        )
        if compare_skills:
            proposal = skill_runner({"baseline": base, "shadow": replay})
            patch = str(proposal.get("patch") or "")
            reasons = list(rails.dangerous_lines(patch)) if patch else ["no patch proposed"]
            files = [
                line[4:].strip()
                for line in patch.splitlines()
                if line.startswith("+++ ")
            ]
            for path in files:
                if rails.frozen_path(path):
                    reasons.append(f"{path} is frozen")
                elif not path.startswith("skills/"):
                    reasons.append(f"{path} is outside skills/")
            steps.append(
                {
                    "step": "skills",
                    "result": {
                        "ok": bool(proposal.get("ok")) and not reasons,
                        "reasons": reasons,
                        "files": files,
                    },
                }
            )
        elif skill_runner is not None:
            steps.append(
                {
                    "step": "skills",
                    "result": {
                        "ok": False,
                        "reason": (
                            "the first pass records the baseline; there is no earlier "
                            "run to compare a skill change against"
                        ),
                    },
                }
            )
        else:
            steps.append(
                {
                    "step": "skills",
                    "result": {"ok": False, "reason": "no skill synthesiser configured"},
                }
            )
        ok = bool(benchmark.get("ok")) and all(
            step["result"].get("ok", True) for step in steps if step["step"] != "skills"
        )
        # A skipped skills step is a reason, not a failed pass: the benchmark run
        # it just saved is the evidence this pass was for.
        if ok and compare_skills:
            ok = bool(steps[-1]["result"].get("ok"))
    except Exception as exc:  # noqa: BLE001 - a failed step is a recorded pass failure
        # The lease is released in `finally`; a crash here would otherwise skip
        # the journal and the state write and look like a hung pass.
        steps.append(
            {"step": "error", "result": {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}}
        )
        ok = False
    finally:
        try:
            release = held.release()
            released = bool(release.get("released"))
            unloaded_models = list(release.get("unloaded") or [])
        except Exception as exc:  # noqa: BLE001 - the lease is what matters most
            release = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
            released = False
            unloaded_models = []
        _journal(
            cfg,
            {
                "at": datetime.now(UTC).isoformat(),
                "kind": "weekly-heavy",
                "ok": ok,
                "steps": [step["step"] for step in steps],
                "lease_released": released,
                "model_unloaded": bool(unloaded_models),
                "restored": list(release.get("restored") or []),
                "budget_minutes": budget_minutes,
            },
        )
        if ok:
            save_state(
                {
                    "completed_at": datetime.now(UTC).isoformat(),
                    "started_at": moment.isoformat(),
                    "benchmark": steps[0]["result"].get("score") if steps else None,
                },
                state_file,
            )
    return {
        "ok": ok,
        "window": window,
        "baseline": base,
        "steps": steps,
        "budget_minutes": budget_minutes,
        "state": str(state_path(state_file)),
    }


def status(cfg: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    return {
        "ok": True,
        "window": due(cfg, now=now),
        "baseline": baseline(cfg),
        "shadow": shadow(cfg),
        "state": str(state_path()),
        "trajectories": trajectories(cfg),
    }

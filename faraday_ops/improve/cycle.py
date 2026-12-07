"""Opt-in nightly and weekly orchestration for improvement opportunities."""
from __future__ import annotations

import contextlib
import json
import math
import os
import sqlite3
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .. import autonomy as autonomy_mod
from .. import config as config_mod
from .. import paths
from .. import seats as seats_mod
from . import apply as apply_mod, candidates as candidates_mod, change as change_mod, checks as checks_mod
from . import plan_stage, research_stage
from . import lessons as lessons_mod, scan as improve_scan_mod, store as store_mod
from . import trial as trial_mod

_KINDS = {"nightly", "weekly"}
_STOP_FILES = ("STOP", "NIGHTSHIFT_STOP", "MISSION_STOP")
_DEFAULT_BUDGET = {
    "max_seconds": 3_600.0,
    # A local model given whole files needs minutes and tens of thousands of tokens.
    "stage_seconds": 600.0,
    "stage_tokens": 32_000,
    "stage_gpu_seconds": 600.0,
    "max_tokens": 200_000,
    "max_gpu_seconds": 2_700.0,
}


def _projects(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    configured = config_mod.get(cfg, "improve", "projects", default=[]) or []
    private_values = config_mod.get(cfg, "improve", "private_projects", default=[]) or []
    if isinstance(private_values, str):
        private_values = [private_values]
    private_paths = {str(Path(str(item)).expanduser().resolve()) for item in private_values}
    if isinstance(configured, (str, Path)):
        configured = [configured]
    found: dict[str, dict[str, Any]] = {}
    for item in configured:
        if isinstance(item, dict):
            raw = item.get("path") or item.get("project")
            private = bool(item.get("private") or item.get("local_only"))
            weight = item.get("weight", 1.0)
        else:
            raw, private, weight = item, False, 1.0
        if not raw:
            continue
        path = str(Path(str(raw)).expanduser().resolve())
        found[path] = {
            "path": path,
            "private": private or path in private_paths,
            "weight": weight,
        }
    db = paths.workbench_db()
    if db.is_file():
        try:
            import sqlite3

            with contextlib.closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)) as connection:
                for (raw,) in connection.execute("SELECT path FROM projects ORDER BY path"):
                    path = str(Path(str(raw)).expanduser().resolve())
                    found.setdefault(
                        path,
                        {"path": path, "private": path in private_paths, "weight": 1.0},
                    )
        except sqlite3.Error:
            pass
    own = str(Path(config_mod.REPO_ROOT).resolve())
    found.setdefault(own, {"path": own, "private": own in private_paths, "weight": 1.0})
    return list(found.values())


def _settings(budget: Any) -> dict[str, float]:
    result = dict(_DEFAULT_BUDGET)
    if isinstance(budget, (int, float)):
        result["max_seconds"] = max(0.0, float(budget))
    elif isinstance(budget, dict):
        for key in result:
            if key in budget:
                try:
                    value = float(budget[key])
                except (TypeError, ValueError):
                    continue
                if math.isfinite(value):
                    result[key] = max(0.0, value)
    return result


def _stop_reason(cfg: dict[str, Any], now: datetime | None = None) -> str:
    data = config_mod.data_dir(cfg)
    for name in _STOP_FILES:
        target = data / name
        if target.exists():
            return f"stop file present: {target}"
    quiet = autonomy_mod.quiet_now(cfg, now)
    if quiet:
        return f"quiet hours {quiet}"
    return ""


def _base(project: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(project), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _tail(result: Any) -> str:
    chunks = [str(getattr(result, "reason", "") or "")]
    for check in getattr(result, "checks", ()) or ():
        if isinstance(check, dict):
            chunks.append(str(check.get("tail") or ""))
    return "\n".join(chunks)[-1800:]


def _project_status(project: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(project), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "git status could not be read"
    if result.returncode:
        return "project is not a readable git checkout"
    return "project has uncommitted changes" if result.stdout.strip() else ""


def _still_in(project: Path, commit: str) -> bool:
    """Is the applied commit still part of the project's branch?"""
    try:
        done = subprocess.run(
            ["git", "-C", str(project), "merge-base", "--is-ancestor", commit, "HEAD"],
            capture_output=True, timeout=10, stdin=subprocess.DEVNULL, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def _weekly_metrics(store: Any, now: datetime) -> dict[str, Any]:
    rows = store.list()
    cutoff = now - timedelta(days=30)
    applied_30d = []
    for row in rows:
        if row.get("state") != "applied":
            continue
        try:
            updated = datetime.fromisoformat(str(row.get("updated_at") or ""))
        except ValueError:
            continue
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=UTC)
        if updated > cutoff:
            continue
        commit = str((row.get("card") or {}).get("applied_commit") or "")
        if commit and _still_in(Path(str(row.get("project") or "")), commit):
            applied_30d.append(row.get("id"))
    return {
        "acceptance": store.stats(),
        "applied_still_present_after_30_days": len(applied_30d),
    }


def _rank_weekly(store: Any, opportunities: list[dict[str, Any]]) -> None:
    stats = store.stats().get("projects") or {}
    for item in opportunities:
        row = store.get(item.get("id", "")) if item.get("id") else None
        if not row:
            continue
        acceptance = float((stats.get(row["project"]) or {}).get("acceptance_rate") or 0.0)
        store.add(
            row["project"],
            row["kind"],
            row["title"],
            cause=str(item.get("cause") or ""),
            evidence=row["evidence"],
            score=float(row.get("score") or 0.0) * (1.0 + acceptance),
            weight=float(row.get("weight") or 1.0),
            local_only=bool(row.get("local_only")),
        )


def cycle(
    cfg: dict[str, Any],
    kind: str = "nightly",
    now: datetime | None = None,
    budget: Any = None,
    *,
    store: Any = None,
    research_runner: Any = None,
    plan_runner: Any = None,
    ask: Any = None,
    proposal_runner: Any = None,
    trial_runner: Any = None,
    attach: Any = None,
    check_runner: Any = None,
    lesson_store: Any = None,
) -> dict[str, Any]:
    """Run an opt-in cadence; budget exhaustion leaves leased work resumable."""
    if kind not in _KINDS:
        raise ValueError("improve cycle kind must be nightly or weekly")
    if config_mod.get(cfg, "improve", "enabled", default=False) is not True:
        return {"ok": False, "reason": "improve.enabled is false", "kind": kind}
    moment = now or datetime.now(UTC)
    limits = _settings(
        budget if budget is not None else config_mod.get(cfg, "improve", "budget", default=None)
    )
    started = time.monotonic()
    improve_store = store or store_mod.OpportunityStore(config_mod.data_dir(cfg) / "improve.db")
    research_runner = research_runner or research_stage.research
    plan_runner = plan_runner or plan_stage.plan
    trial_runner = trial_runner or trial_mod.run
    attach = attach or apply_mod.attach
    check_runner = check_runner or checks_mod.opportunity
    stop = _stop_reason(cfg, moment)
    if stop:
        return {
            "ok": True,
            "kind": kind,
            "scanned": 0,
            "completed": 0,
            "tests": 0,
            "failed": 0,
            "failures": [],
            "blocked": [],
            "unlooked": [{"reason": stop}],
            "problems": [],
            "skipped": [],
            "cost": {"seconds": 0.0, "tokens_estimated": 0, "gpu_seconds": 0.0},
            "checkpoint": True,
            "at": moment.isoformat(),
        }
    project_rows = _projects(cfg)
    report = improve_scan_mod.scan(cfg, project_rows, moment)
    lesson_problem = False

    def remember(call: Any, default: Any) -> Any:
        nonlocal lesson_problem
        try:
            return call()
        except (sqlite3.Error, OSError, ValueError, store_mod.StoreError) as exc:
            if not lesson_problem:
                lesson_problem = True
                report.setdefault("problems", []).append(
                    {"source": "lessons", "reason": f"{type(exc).__name__}: {exc}"}
                )
            return default

    lesson_store = lesson_store or lessons_mod.LessonStore(config_mod.data_dir(cfg) / "improve-lessons.db")
    remember(lambda: lesson_store.refresh(improve_store), None)
    for row in project_rows:
        if str(row["path"]) == str(Path(config_mod.REPO_ROOT).resolve()):
            continue  # Faraday's own checks belong to its own gates
        made, problem = check_runner(row)
        if made:
            report.setdefault("opportunities", []).append(made)
        if problem:
            report.setdefault("problems", []).append({"source": f"checks: {row['path']}", "reason": problem})
    seen_before = {row["id"] for row in improve_store.list()}
    candidates: list[dict[str, Any]] = []
    for item in report.get("opportunities") or []:
        row = improve_store.add(
            item["project"],
            item["kind"],
            item["title"],
            cause=item["cause"],
            evidence=item.get("evidence") or {},
            score=item.get("score", 0),
            weight=item.get("weight", 1),
            local_only=item.get("local_only", False),
        )
        row["cause"] = item["cause"]
        row["new_this_cycle"] = row["id"] not in seen_before
        candidates.append(row)
    if kind == "weekly":
        _rank_weekly(improve_store, candidates)

    cost = {"seconds": 0.0, "tokens_estimated": 0, "gpu_seconds": 0.0}
    failures: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    unlooked: list[dict[str, Any]] = []
    completed = 0
    tests = 0
    owner_project = str(Path(config_mod.REPO_ROOT).resolve())

    def checkpoint_reason() -> str:
        if time.monotonic() - started >= limits["max_seconds"]:
            return "cycle time budget reached"
        if cost["tokens_estimated"] >= limits["max_tokens"]:
            return "cycle token budget reached"
        if cost["gpu_seconds"] >= limits["max_gpu_seconds"]:
            return "cycle GPU budget reached"
        return _stop_reason(cfg, moment)

    worker = f"improve-{kind}-{id(report)}"
    new_ids = {row["id"] for row in candidates if row.get("new_this_cycle")}

    def measured_ask(model_cfg: dict[str, Any], prompt: str, **kwargs: Any) -> str:
        reason = checkpoint_reason()
        if reason:
            raise research_stage.StageCheckpoint(reason)
        remaining_tokens = int(limits["max_tokens"] - cost["tokens_estimated"])
        if remaining_tokens <= 0:
            raise research_stage.StageCheckpoint("cycle token budget reached")
        private_call = bool(kwargs.get("private"))
        timeout = min(float(kwargs.get("timeout_s", limits["stage_seconds"])), limits["stage_seconds"])
        resolution = seats_mod.resolve(
            model_cfg,
            route="deep",
            prompt=prompt,
            project_private=private_call,
            mode="plan",
        )
        spec = resolution.chat_spec
        provider_name = str(spec.get("provider") or "").casefold()
        endpoint = str(spec.get("base_url") or spec.get("host") or "")
        local_call = private_call or provider_name in {"ollama", "local"} or endpoint.startswith(
            ("http://127.0.0.1", "http://localhost", "http://[::1]")
        )
        if local_call:
            timeout = min(timeout, limits["stage_gpu_seconds"])
            if timeout <= 0:
                raise research_stage.StageCheckpoint("stage GPU time cap reached")
        token_cap = min(int(kwargs.get("token_cap", limits["stage_tokens"])), remaining_tokens)
        started_call = time.monotonic()
        reply = (ask or research_stage._default_ask)(
            model_cfg,
            prompt,
            **{
                **kwargs,
                "timeout_s": timeout,
                "token_cap": token_cap,
            },
        )
        elapsed = max(0.0, time.monotonic() - started_call)
        cost["tokens_estimated"] += (len(prompt) + len(str(reply))) // 4
        if local_call:
            cost["gpu_seconds"] += elapsed
        if elapsed > timeout:
            raise research_stage.StageCheckpoint("stage time cap reached")
        if cost["tokens_estimated"] > limits["max_tokens"]:
            raise research_stage.StageCheckpoint("cycle token budget reached")
        if cost["gpu_seconds"] > limits["max_gpu_seconds"]:
            raise research_stage.StageCheckpoint("cycle GPU budget reached")
        return str(reply)

    def make_candidate(
        item: dict[str, Any], plan_value: dict[str, Any], project: Path, base: str, number: int, wanted: int,
        tried: list[trial_mod.TrialResult],
    ) -> dict[str, Any]:
        """One candidate fix: up to two attempts, each judged by trial.run on its own clean copy of `base`.

        It sees only the plan and its own failed attempt, never another candidate. Returns the last trial and
        its result (None when nothing reached the judge), how long it took, and why it stopped, if a limit did.
        """
        began = time.monotonic()
        trial_result = None
        trial = None
        diff = ""
        stopped = ""
        spent = 0.0
        for attempt in range(2):
            if checkpoint_reason():
                stopped = "trial checkpointed by cycle budget"
                break
            failure_context = (
                {"reason": trial_result.reason, "tail": _tail(trial_result)}
                if attempt and trial_result is not None
                else None
            )
            try:
                diff = (proposal_runner or change_mod.propose)(
                    cfg,
                    plan_value,
                    project=project,
                    base=base,
                    attempt=attempt + 1,
                    failure=failure_context,
                    private=bool(item["local_only"]),
                    seat=str((item.get("evidence") or {}).get("seat") or ""),
                    ask=measured_ask,
                    timeout_s=limits["stage_seconds"],
                    token_cap=int(limits["stage_tokens"]),
                    **({"candidate": number, "candidates": wanted} if wanted > 1 else {}),
                )
            except research_stage.StageCheckpoint as exc:
                stopped = str(exc)
                break
            except Exception as exc:  # noqa: BLE001 - one opportunity never ends the cycle
                trial_result = trial_mod._result(time.monotonic(), f"{exc}"[:500])
                continue
            diff = str(diff or "")
            trial = trial_mod.Trial(
                project=project,
                base=base,
                diff=diff,
                measure=tuple(plan_value.get("measure", {}).get("argv") or ()),
                better=str(plan_value.get("measure", {}).get("direction") or ""),
                checks=tuple(tuple(command) for command in plan_value.get("checks") or ()),
                frozen=checks_mod.frozen(
                    [plan_value.get("measure", {}).get("argv") or (), *(plan_value.get("checks") or ())]
                ),
            )
            try:
                trial_result = trial_runner(
                    trial,
                    timeout_s=min(
                        limits["stage_seconds"],
                        float(config_mod.get(cfg, "improve", "trial_timeout_s", default=300.0)),
                    ),
                )
            except Exception as exc:  # a judge that breaks loses this candidate only
                if wanted == 1:
                    raise
                trial_result = trial_mod._result(time.monotonic(), f"the judge failed: {type(exc).__name__}: {exc}"[:500])
            tried.append(trial_result)
            spent += float(getattr(trial_result, "seconds", 0.0) or 0.0)
            cost["seconds"] += float(getattr(trial_result, "seconds", 0.0) or 0.0)
            if trial_result.ok:
                break
        return {
            "n": number, "trial": trial, "result": trial_result, "diff": diff, "stopped": stopped,
            "seconds": max(spent, time.monotonic() - began),
        }

    while True:
        reason = checkpoint_reason()
        if reason:
            unlooked.extend(
                {"id": row["id"], "project": row["project"], "reason": reason}
                for row in improve_store.list()
                if row.get("state") in {"seen", "researched", "planned", "tested"}
            )
            break
        item = improve_store.claim(worker, project_limit=1, now=moment)
        if item is None:
            break
        item["new_this_cycle"] = item["id"] in new_ids
        item["local_only"] = bool(item.get("local_only"))
        item["cause"] = next(
            (row["cause"] for row in candidates if row["id"] == item["id"]),
            "",
        )
        if item["project"] == owner_project and item["state"] in {"planned", "tested"}:
            blocked.append(
                {
                    "id": item["id"],
                    "reason": "Faraday self-build rails own implementation; use the night shift",
                }
            )
            continue

        if item["state"] == "seen":
            try:
                research_result = research_runner(
                    cfg, item, now=moment, ask=measured_ask,
                    timeout_s=limits["stage_seconds"], token_cap=int(limits["stage_tokens"]),
                )
            except research_stage.StageCheckpoint as exc:
                unlooked.append({"id": item["id"], "project": item["project"], "reason": str(exc)})
                break
            except Exception as exc:  # noqa: BLE001 - one opportunity never ends the cycle
                failures.append(
                    improve_store.advance(
                        item["id"], "failed", f"research failed: {type(exc).__name__}: {exc}",
                        evidence={"research_failure": f"{type(exc).__name__}: {exc}"[:500]},
                        worker=worker,
                    )
                )
                continue
            if research_result.get("checkpoint"):
                unlooked.append({"id": item["id"], "project": item["project"], "reason": research_result.get("reason", "research checkpoint")})
                break
            if not research_result.get("ok"):
                failures.append(
                    improve_store.advance(
                        item["id"], "failed",
                        str(research_result.get("reason") or "research failed"),
                        evidence={"research_failure": str(research_result.get("reason") or "")[:500]},
                        worker=worker,
                    )
                )
                continue
            improve_store.advance(
                item["id"], "researched", "bounded, sourced research completed; unknown is valid",
                evidence={"research": research_result}, worker=worker,
            )
            continue

        if item["state"] == "researched":
            picked: list[dict[str, Any]] = []
            if config_mod.get(cfg, "improve", "show_lessons", default=False) is True:
                picked = remember(
                    lambda: lesson_store.pick(
                        item["project"], item["kind"], cause=item["cause"], private=item["local_only"]
                    ),
                    [],
                )
            try:
                plan_result = plan_runner(
                    cfg, item, research_result=(item.get("evidence") or {}).get("research"),
                    ask=measured_ask, timeout_s=limits["stage_seconds"],
                    token_cap=int(limits["stage_tokens"]),
                    **({"lessons": lessons_mod.lines(picked)} if picked else {}),
                )
            except research_stage.StageCheckpoint as exc:
                unlooked.append({"id": item["id"], "project": item["project"], "reason": str(exc)})
                break
            except Exception as exc:  # noqa: BLE001 - one opportunity never ends the cycle
                failures.append(
                    improve_store.advance(
                        item["id"], "failed", f"plan failed: {type(exc).__name__}: {exc}",
                        evidence={"plan_failure": f"{type(exc).__name__}: {exc}"[:500]},
                        worker=worker,
                    )
                )
                continue
            if plan_result.get("checkpoint"):
                unlooked.append({"id": item["id"], "project": item["project"], "reason": plan_result.get("reason", "plan checkpoint")})
                break
            if not plan_result.get("ok"):
                failures.append(
                    improve_store.advance(
                        item["id"], "failed",
                        str(plan_result.get("reason") or "plan validation failed"),
                        evidence={"plan_failure": str(plan_result.get("reason") or "")[:500]},
                        worker=worker,
                    )
                )
                continue
            planned_evidence: dict[str, Any] = {"plan": plan_result["plan"], "seat": plan_result.get("seat")}
            if picked:
                planned_evidence["lessons"] = [row["id"] for row in picked]
            improve_store.advance(
                item["id"], "planned", "plan passed strict schema and project command validation",
                evidence=planned_evidence, worker=worker,
            )
            if item["project"] == owner_project:
                blocked.append(
                    {"id": item["id"], "reason": "Faraday self-build rails own implementation; use the night shift"}
                )
            continue

        if item["state"] == "tested":
            if item.get("card"):
                # It was waiting for room among the owner's cards.
                moved = improve_store.advance(
                    item["id"], "ready", "there is room for it now", evidence=item.get("evidence") or {}, worker=worker
                )
                if moved["state"] == "ready":
                    completed += 1
                else:
                    unlooked.append({"id": item["id"], "project": item["project"], "reason": "enough cards are waiting"})
            else:
                failures.append(
                    improve_store.advance(item["id"], "failed", "the tested change was not kept", worker=worker)
                )
            continue

        if item["state"] != "planned":
            continue
        if item.get("new_this_cycle") and kind == "nightly" and tests >= 2:
            unlooked.append(
                {"id": item["id"], "project": item["project"], "reason": "nightly limit of two new tests"}
            )
            break
        if item.get("new_this_cycle") and kind == "nightly":
            tests += 1
        project = Path(item["project"]).resolve()
        dirty = _project_status(project)
        base = _base(project)
        if dirty or not base:
            failures.append(
                improve_store.advance(
                    item["id"], "failed", dirty or "project has no commit to test", worker=worker
                )
            )
            continue
        plan_value = (item.get("evidence") or {}).get("plan") or {}
        wanted = candidates_mod.wanted(cfg)
        tried: list[trial_mod.TrialResult] = []
        made: list[dict[str, Any]] = []  # a candidate that was made and judged, in order
        notes: dict[int, str] = {}  # why a candidate was never judged
        stopped = ""
        for number in range(1, wanted + 1):
            if number > 1:
                # A later candidate starts only when no limit is reached and the time left would hold
                # one as long as the slowest so far.
                left = limits["max_seconds"] - (time.monotonic() - started)
                slowest = max(row["seconds"] for row in made) if made else 0.0
                why = checkpoint_reason() or ("not enough time left in the cycle" if left < slowest else "")
                if why:
                    notes.update({later: f"not started: {why}" for later in range(number, wanted + 1)})
                    break
            row = make_candidate(item, plan_value, project, base, number, wanted, tried)
            if row["result"] is not None:
                made.append(row)
            else:
                notes[number] = f"nothing was judged: {row['stopped']}"
            if row["stopped"]:
                stopped = row["stopped"]
                notes.update({later: f"not started: {stopped}" for later in range(number + 1, wanted + 1)})
                break
        best = candidates_mod.choose(made)
        winner = made[best] if best is not None else None
        log = candidates_mod.entries(made, best, wanted, notes)
        trial_result = winner["result"] if winner else (made[-1]["result"] if made else None)
        if winner:
            stopped = ""  # what was kept stands; a stop only ended the later candidates
            evidence = {
                **trial_result.evidence(),
                "base": base,
                "plan": plan_value,
                "seat": (item.get("evidence") or {}).get("seat", ""),
                "risk": plan_value.get("risk", ""),
            }
            if wanted > 1:
                evidence["candidates"] = log
            improve_store.advance(
                item["id"], "tested", "trial.run measured improvement with checks passing",
                evidence=evidence, worker=worker,
            )
            # The whole diff goes into the card: evidence is bounded and would cut it.
            try:
                attach(improve_store, item["id"], winner["trial"], trial_result)
                completed += 1
            except ValueError as exc:
                if improve_store.get(item["id"])["state"] == "tested" and improve_store.get(item["id"]).get("card"):
                    unlooked.append({"id": item["id"], "project": item["project"], "reason": str(exc)})
                else:
                    failures.append(improve_store.advance(item["id"], "failed", str(exc)[:500]))
        elif stopped:
            unlooked.append({"id": item["id"], "project": item["project"], "reason": stopped})
        else:
            failure = getattr(trial_result, "reason", "trial failed") if trial_result else "no diff proposed"
            failed_evidence: dict[str, Any] = {"trial_failure": str(failure)[:500]}
            if wanted > 1:
                failed_evidence["candidates"] = log
            failures.append(
                improve_store.advance(
                    item["id"], "failed", str(failure)[:500], evidence=failed_evidence, worker=worker,
                )
            )
        measured = [done for done in tried if lessons_mod.verdict(done.reason)]
        # Stopped part way: the next cycle tries again, and what it measures counts once.
        if measured and not stopped:
            final = trial_result if trial_result in measured else measured[-1]
            first = measured[0].reason if len(measured) > 1 and measured[0] is not final else ""
            remember(
                lambda: lesson_store.record(item, plan_value, final, first_failure=first, now=moment), ""
            )
            shown = (item.get("evidence") or {}).get("lessons") or []
            remember(lambda: lesson_store.mark_shown(shown, ok=final.ok), None)

    if kind == "weekly":
        # One bounded research request per configured project and fixed Faraday area,
        # regardless of whether a scan found a repairable opportunity.
        weekly_research: list[dict[str, Any]] = []
        researched_projects = {str(row["path"]) for row in project_rows}
        for project in sorted(researched_projects):
            if checkpoint_reason():
                unlooked.append({"project": project, "reason": checkpoint_reason()})
                continue
            sample = {
                "project": project,
                "kind": "weekly_project",
                "cause": "weekly_project_review",
                "local_only": any(
                    row["path"] == project and row.get("private") for row in project_rows
                ),
                "evidence": {"count": 0, "reasons": []},
            }
            result = research_runner(
                cfg,
                sample,
                now=moment,
                ask=measured_ask,
                timeout_s=limits["stage_seconds"],
                token_cap=int(limits["stage_tokens"]),
            )
            weekly_research.append(
                {"project": project, "scope": "project", "findings": result.get("findings") or []}
            )
            if result.get("checkpoint"):
                unlooked.append({"project": project, "reason": result.get("reason", "research checkpoint")})
        for area in ("code", "tests", "docs", "operations", "dependencies"):
            if checkpoint_reason():
                unlooked.append({"project": owner_project, "area": area, "reason": checkpoint_reason()})
                continue
            sample = {
                "project": owner_project,
                "kind": "weekly_area",
                "cause": f"weekly_{area}",
                "local_only": False,
                "evidence": {"count": 0, "reasons": []},
            }
            result = research_runner(
                cfg,
                sample,
                now=moment,
                ask=measured_ask,
                timeout_s=limits["stage_seconds"],
                token_cap=int(limits["stage_tokens"]),
            )
            weekly_research.append(
                {"project": owner_project, "scope": area, "findings": result.get("findings") or []}
            )
            if result.get("checkpoint"):
                unlooked.append({"project": owner_project, "area": area, "reason": result.get("reason", "research checkpoint")})
        if not checkpoint_reason():
            tools = research_runner(
                cfg,
                {
                    "project": owner_project,
                    "kind": "weekly_tools",
                    "cause": "weekly_new_tools",
                    "local_only": False,
                    "evidence": {"count": 0, "reasons": []},
                },
                now=moment,
                ask=measured_ask,
                timeout_s=limits["stage_seconds"],
                token_cap=int(limits["stage_tokens"]),
            )
            weekly_research.append(
                {"project": owner_project, "scope": "new_tools", "findings": tools.get("findings") or []}
            )
            if tools.get("checkpoint"):
                unlooked.append({"project": owner_project, "area": "new_tools", "reason": tools.get("reason", "research checkpoint")})

    if kind == "weekly":
        weekly_metrics = _weekly_metrics(improve_store, moment)
    else:
        weekly_metrics = {}
    cost["seconds"] += max(0.0, time.monotonic() - started)
    result = {
        "ok": True,
        "kind": kind,
        "scanned": len(report.get("opportunities") or []),
        "completed": completed,
        "tests": tests,
        "failed": len(failures),
        "failures": failures,
        "blocked": blocked,
        "unlooked": unlooked,
        "problems": report.get("problems") or [],
        "skipped": report.get("skipped") or [],
        "cost": cost,
        "checkpoint": bool(unlooked),
        "pending": sum(
            row.get("state") in {"seen", "researched", "planned", "tested"}
            for row in improve_store.list()
        ),
        "weekly": weekly_metrics,
        "weekly_research": weekly_research if kind == "weekly" else [],
        "at": moment.isoformat(),
    }
    target = config_mod.data_dir(cfg) / f"improve-{kind}-latest.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(result, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    os.replace(temporary, target)
    return result


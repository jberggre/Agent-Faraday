"""Deterministic scans of local operational evidence."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .. import config as config_mod
from .. import gaps as gaps_mod
from .. import goals as goals_mod
from .. import needs_owner as needs_owner_mod
from .. import paths
from ..workbench.checkpoint import CheckpointError, CheckpointStore

WINDOW_DAYS = 30
MIN_FAILURES = 2
# What the runtime writes as the reason a run failed, in the order it is looked for.
_REASONS = (
    ("step budget", "step_budget"),
    ("runtime budget", "time_budget"),
    ("returned no text", "empty_reply"),
    ("tool_loop", "tool_loop"),
    ("model_error", "model_error"),
    ("approval_denied", "approval_denied"),
    ("process that owned", "process_lost"),
    ("timeout", "timeout"),
    ("timed out", "timeout"),
)
_APPROVAL_KINDS = {"write", "shell", "network", "delegate", "mcp", "desktop"}
_OFFLINE_GOAL_SOURCES = {"gate", "ledger", "release", "sidejobs"}


def _moment(now: datetime | None) -> datetime:
    value = now or datetime.now(UTC)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _canonical(path: str | Path) -> str:
    return str(Path(path).expanduser().resolve())


def _project_rows(projects: Any, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    configured_private = bool(config_mod.get(cfg, "seats", "project_private", default=False))
    for item in projects or []:
        if isinstance(item, dict):
            raw_path = item.get("path") or item.get("project")
            private = bool(item.get("private") or item.get("local_only") or configured_private)
            weight = item.get("weight", 1.0)
        else:
            raw_path = item
            private = configured_private
            weight = 1.0
        if not raw_path:
            continue
        path = _canonical(str(raw_path))
        if any(row["path"] == path for row in rows):
            continue
        try:
            parsed_weight = max(0.0, float(weight))
        except (TypeError, ValueError):
            parsed_weight = 1.0
        rows.append(
            {
                "path": path,
                "local_only": private,
                "weight": parsed_weight,
            }
        )
    return rows


def _reason_code(reason: str) -> str:
    """A fixed code, so no text from a run can reach the evidence."""
    text = reason.strip().casefold()
    if not text:
        return "no_reason"
    return next((code for words, code in _REASONS if words in text), "other")


def _project_for(workspace: str, projects: dict[str, dict[str, Any]]) -> str | None:
    """The project a run's folder belongs to: itself, or the nearest one that contains it."""
    if not workspace:
        return None
    path = Path(_canonical(workspace))
    return next((str(p) for p in (path, *path.parents) if str(p) in projects), None)


def _kind_code(value: str) -> str:
    chosen = str(value or "").strip().casefold()
    return chosen if chosen in _APPROVAL_KINDS else "other"


def _opportunity(
    project: dict[str, Any],
    kind: str,
    cause: str,
    title: str,
    source: str,
    *,
    count: int,
    ids: list[str],
    reasons: list[str] | None = None,
    score: float = 1.0,
) -> dict[str, Any]:
    evidence: dict[str, Any] = {
        "source": source,
        "count": count,
        "ids": ids[:100],
    }
    if reasons:
        evidence["reasons"] = sorted(set(reasons))
    return {
        "project": project["path"],
        "kind": kind,
        "cause": cause,
        "title": title,
        "evidence": evidence,
        "source": source,
        "score": score,
        "weight": project["weight"],
        "local_only": project["local_only"],
    }


def _problem(problems: list[dict[str, str]], source: str, reason: str) -> None:
    problems.append({"source": source, "reason": str(reason)[:300]})


def _read_workbench(
    now: datetime,
    projects: dict[str, dict[str, Any]],
    opportunities: list[dict[str, Any]],
    problems: list[dict[str, str]],
) -> None:
    path = paths.workbench_db()
    if not path.is_file():
        _problem(problems, "workbench", "there is no run history on this computer yet")
        return
    since = _moment(now) - timedelta(days=WINDOW_DAYS)
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        connection.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        _problem(problems, "workbench", f"could not open workbench database: {exc}")
        return
    try:
        run_rows = connection.execute(
            "SELECT id, workspace, status, reason, budget, created_at FROM runs "
                "ORDER BY created_at DESC"
        ).fetchall()
        runs: dict[str, tuple[str, bool]] = {}
        failures: dict[tuple[str, str], list[str]] = defaultdict(list)
        for row in run_rows:
            try:
                if _moment(datetime.fromisoformat(str(row["created_at"]))) < since:
                    continue
            except ValueError:
                continue
            project_path = _project_for(str(row["workspace"] or ""), projects)
            if project_path is None:
                continue
            run_id = str(row["id"])
            try:
                budget = json.loads(row["budget"] or "{}")
            except (TypeError, ValueError):
                budget = {}
            private_run = bool((budget or {}).get("private")) if isinstance(budget, dict) else False
            runs[run_id] = (project_path, private_run)
            if not private_run and str(row["status"]).casefold() == "failed":
                failures[(project_path, _reason_code(str(row["reason"] or "")))].append(run_id)
        for (project_path, reason), ids in sorted(failures.items()):
            if len(ids) < MIN_FAILURES:
                continue
            project = projects[project_path]
            opportunities.append(
                _opportunity(
                    project,
                    "failed_run",
                    f"failed:{reason}",
                    f"{len(ids)} runs failed the same way: {reason.replace('_', ' ')}",
                    "workbench.runs",
                    count=len(ids),
                    ids=ids,
                    reasons=[reason],
                    score=min(9.0, 3.0 + len(ids)),
                )
            )

        reverted: dict[str, list[str]] = defaultdict(list)
        checkpoints = CheckpointStore(paths.home() / "rollback")
        for run_id, (project_path, private_run) in runs.items():
            if private_run:
                continue
            try:
                if any(step.get("restored") for step in checkpoints.steps(run_id)):
                    reverted[project_path].append(run_id)
            except (CheckpointError, OSError, ValueError, KeyError, TypeError):
                _problem(problems, "rollback", f"the undo record of run {run_id} is unreadable")
        for project_path, ids in sorted(reverted.items()):
            opportunities.append(
                _opportunity(
                    projects[project_path],
                    "reverted_turn",
                    "reverted_turn",
                    "Review reverted turns",
                    "rollback",
                    count=len(ids),
                    ids=sorted(set(ids)),
                )
            )

        approval_rows = connection.execute(
            "SELECT a.id, a.run_id, a.kind, a.status FROM approvals a"
        ).fetchall()
        denied: dict[tuple[str, str], list[str]] = defaultdict(list)
        for row in approval_rows:
            if str(row["status"] or "").casefold() not in {"denied", "rejected"}:
                continue
            run = runs.get(str(row["run_id"]))
            if not run or run[1]:
                continue
            denied[(run[0], _kind_code(str(row["kind"])))].append(str(row["id"]))
        for (project_path, kind), ids in sorted(denied.items()):
            if len(ids) < 3:
                continue
            opportunities.append(
                _opportunity(
                    projects[project_path],
                    "denied_approval",
                    f"repeated_denials:{kind}",
                    "Review repeated denied approvals",
                    "workbench.approvals",
                    count=len(ids),
                    ids=sorted(ids),
                    reasons=["three or more denials"],
                )
            )
    except (sqlite3.Error, OSError) as exc:
        _problem(problems, "workbench", f"workbench evidence is unreadable: {exc}")
    finally:
        connection.close()


def _read_needs_owner(
    cfg: dict[str, Any],
    project: dict[str, Any] | None,
    now: datetime,
    opportunities: list[dict[str, Any]],
    problems: list[dict[str, str]],
) -> None:
    path = needs_owner_mod.queue_path(cfg)
    if not path.is_file():
        return
    if project is None:
        return
    older_than = now - timedelta(days=7)
    ids: list[str] = []
    try:
        with path.open(encoding="utf-8") as handle:
            for number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    _problem(problems, "needs_owner", f"invalid record at line {number}")
                    continue
                if not isinstance(item, dict) or item.get("status") != "open":
                    continue
                try:
                    created = datetime.fromisoformat(str(item.get("created_at") or ""))
                except ValueError:
                    _problem(problems, "needs_owner", f"invalid timestamp at line {number}")
                    continue
                if created.tzinfo is None:
                    created = created.replace(tzinfo=UTC)
                if created.astimezone(UTC) < older_than and item.get("id"):
                    ids.append(str(item["id"]))
    except OSError as exc:
        _problem(problems, "needs_owner", f"cannot read needs-owner queue: {exc}")
        return
    if ids:
        opportunities.append(
            _opportunity(
                project,
                "needs_owner",
                "open_over_7_days",
                "Review long-open owner decisions",
                "needs_owner",
                count=len(ids),
                ids=sorted(ids),
            )
        )


def _read_goals(
    cfg: dict[str, Any],
    project: dict[str, Any] | None,
    now: datetime,
    opportunities: list[dict[str, Any]],
    problems: list[dict[str, str]],
    skipped: list[dict[str, str]],
) -> None:
    if project is None:
        return
    try:
        goals_file = goals_mod.load(cfg)
    except Exception as exc:  # noqa: BLE001 - a source that breaks is reported, not fatal
        _problem(problems, "goals", f"goal file is unreadable: {exc}")
        return
    if goals_file.missing:
        _problem(problems, "goals", "goal file is unavailable")
        return
    for goal in goals_file.goals:
        if not goal.scorable:
            continue
        if goal.source not in _OFFLINE_GOAL_SOURCES:
            skipped.append({"source": "goals", "reason": f"goal {goal.id!r} needs a measure this scan does not take"})
            continue
        try:
            measurement = goals_mod._measure(
                cfg, goal.metric, goal.source, now=now
            )
        except Exception as exc:  # noqa: BLE001 - a source that breaks is reported, not fatal
            _problem(problems, "goals", f"measurement for goal {goal.id!r} failed: {exc}")
            continue
        value = measurement.get("value")
        target = goal.target_value
        if not measurement.get("measured"):
            _problem(problems, "goals", f"goal {goal.id!r} has no readable measurement")
            continue
        if value is None or target is None:
            continue
        try:
            numeric_value = float(value)
        except (TypeError, ValueError):
            _problem(problems, "goals", f"goal {goal.id!r} measurement is not numeric")
            continue
        met = numeric_value >= target if goal.wants_up else numeric_value <= target
        if not met:
            opportunities.append(
                _opportunity(
                    project,
                    "goal_gap",
                    f"goal:{goal.id}",
                    "Review a goal behind target",
                    "goals",
                    count=1,
                    ids=[goal.id],
                    reasons=["measured below target"],
                    score=4.0,
                )
            )


def _read_gaps(
    cfg: dict[str, Any],
    project: dict[str, Any] | None,
    opportunities: list[dict[str, Any]],
    problems: list[dict[str, str]],
) -> None:
    if project is None:
        return
    try:
        report = gaps_mod.scan(cfg, root=Path(project["path"]))
    except Exception as exc:  # noqa: BLE001 - a source that breaks is reported, not fatal
        _problem(problems, "gaps", f"Faraday gap scan is unreadable: {exc}")
        return
    candidates = report.get("candidates") or []
    if candidates:
        opportunities.append(
            _opportunity(
                project,
                "faraday_gap",
                "faraday_gaps",
                "Review measured Faraday gaps",
                "gaps",
                count=len(candidates),
                ids=sorted(
                    str(item.get("id") or "unknown")
                    for item in candidates
                    if isinstance(item, dict)
                ),
                score=3.0,
            )
        )


def scan(
    cfg: dict[str, Any],
    projects: Any,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return opportunities built only from counts, reason codes and record IDs."""
    moment = _moment(now)
    project_rows = _project_rows(projects, cfg)
    project_map = {row["path"]: row for row in project_rows}
    own_path = _canonical(config_mod.REPO_ROOT)
    own_project = project_map.get(own_path)
    opportunities: list[dict[str, Any]] = []
    problems: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []

    _read_workbench(moment, project_map, opportunities, problems)
    _read_needs_owner(cfg, own_project, moment, opportunities, problems)
    _read_goals(cfg, own_project, moment, opportunities, problems, skipped)
    _read_gaps(cfg, own_project, opportunities, problems)

    unique: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in opportunities:
        key = (item["project"], item["kind"], item["cause"])
        if key in unique:
            previous = unique[key]
            previous["evidence"]["count"] += item["evidence"]["count"]
            previous["evidence"]["ids"] = sorted(
                set(previous["evidence"]["ids"] + item["evidence"]["ids"])
            )[:100]
        else:
            unique[key] = item
    return {
        "at": moment.isoformat(),
        "projects": [
            {"path": row["path"], "local_only": row["local_only"]}
            for row in project_rows
        ],
        "opportunities": sorted(
            unique.values(),
            key=lambda item: (item["project"], item["kind"], item["cause"]),
        ),
        "problems": problems,
        "skipped": skipped,
    }

"""The initiative list: durable actions Faraday can take without the owner.

The deterministic queue is rebuilt from state every tick. That is the right shape
for "a stale order exists", but it has no memory of "I already looked at this".
An action that only writes a journal line is therefore born again on the next
tick, forever, and the owner never sees a decision to make.

This module is the missing state. A planning round (see `sprint.py`) writes at
most three actions here; `work_queue` exposes the open ones as ordinary jobs, and
`worker` executes them. The only action kinds that exist are the two the
repository's boundary allows:

* ``research`` — read sources and write a sourced brief. No money, no customer,
  no upload.
* ``proposal`` — put one decision in `needs_owner` and stop. This is the
  `prepare` boundary in data form.

The ledger is append-only JSON lines, like `autonomy.jsonl`. A status change is
a new line, and the last line for an id wins: a crashed writer cannot leave a
truncated file that loses the whole list.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import goals as goals_mod
from . import needs_owner as needs_owner_mod
from . import plugin_api

# Resolved lazily so importing this module does not load plugins. Tests may
# monkeypatch `initiative.research_mod` directly.
research_mod = None


def _research():
    if research_mod is not None:
        return research_mod
    return next(iter(plugin_api.active().research_backends.values()), None)

NAME = "initiative.jsonl"
OPEN = "open"
DONE = "done"
FAILED = "failed"
STATUSES = (OPEN, DONE, FAILED)
KINDS = ("research", "proposal")
MAX_ACTIONS = 3
MAX_ATTEMPTS = 2
DEDUPE_DAYS = 7
MAX_TITLE = 200
MAX_DETAIL = 4000


def queue_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else config_mod.data_dir(cfg) / NAME


def _load(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    items: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and payload.get("id"):
            items.append(payload)
    return items


def _append(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True, default=str) + "\n")


def _latest(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One record per id, in first-seen order. The last write is the state."""
    order: list[str] = []
    latest: dict[str, dict[str, Any]] = {}
    for item in items:
        key = str(item["id"])
        if key not in latest:
            order.append(key)
        latest[key] = item
    return [latest[key] for key in order]


def all_actions(cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    return _latest(_load(queue_path(cfg, path)))


def open_actions(cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    return [item for item in all_actions(cfg, path=path) if item.get("status") == OPEN]


def _stamp(value: Any) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _recent(item: dict[str, Any], moment: datetime) -> bool:
    stamp = _stamp(item.get("completed_at") or item.get("created_at"))
    return stamp is not None and moment - stamp <= timedelta(days=DEDUPE_DAYS)


def _normal(text: Any) -> str:
    return " ".join(str(text or "").lower().split())


def _same_action(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if left.get("kind") != right.get("kind") or left.get("goal") != right.get("goal"):
        return False
    if _normal(left.get("title")) != _normal(right.get("title")):
        return False
    left_subject = _normal((left.get("payload") or {}).get("subject"))
    right_subject = _normal((right.get("payload") or {}).get("subject"))
    return left_subject == right_subject


def record(
    cfg: dict[str, Any],
    *,
    kind: str,
    goal: str,
    title: str,
    detail: str = "",
    subject: str = "",
    source: str = "planner",
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Add one action, or reuse a recent one with the same work."""
    moment = now or datetime.now(UTC)
    chosen = str(kind or "").strip().lower()
    if chosen not in KINDS:
        return {"ok": False, "reason": f"unknown action kind {kind!r}; use {', '.join(KINDS)}"}
    title_text = " ".join(str(title or "").split())[:MAX_TITLE]
    if not title_text:
        return {"ok": False, "reason": "an action needs a title"}
    candidate = {
        "kind": chosen,
        "goal": str(goal or ""),
        "title": title_text,
        "payload": {"subject": " ".join(str(subject or "").split())[:MAX_TITLE]},
    }
    target = queue_path(cfg, path)
    for item in all_actions(cfg, path=path):
        if (
            item.get("status") in (OPEN, DONE)
            and _same_action(item, candidate)
            and (item.get("status") == OPEN or _recent(item, moment))
        ):
            return {"ok": True, "action": item, "duplicate": True}
    item = {
        "id": f"ia-{moment.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}",
        "created_at": moment.isoformat(),
        "updated_at": moment.isoformat(),
        "kind": chosen,
        "goal": candidate["goal"],
        "title": title_text,
        "detail": " ".join(str(detail or "").split())[:MAX_DETAIL],
        "payload": candidate["payload"],
        "source": str(source or "planner")[:80],
        "status": OPEN,
        "attempts": 0,
        "last_error": "",
    }
    _append(target, item)
    return {"ok": True, "action": item, "duplicate": False}


def _update(
    cfg: dict[str, Any],
    action_id: str,
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
    **changes: Any,
) -> dict[str, Any] | None:
    moment = now or datetime.now(UTC)
    for item in all_actions(cfg, path=path):
        if item.get("id") != action_id:
            continue
        updated = {**item, **changes, "updated_at": moment.isoformat()}
        if updated.get("status") in (DONE, FAILED):
            updated["completed_at"] = moment.isoformat()
        _append(queue_path(cfg, path), updated)
        return updated
    return None


def complete(
    cfg: dict[str, Any],
    action_id: str,
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
    detail: str = "",
) -> dict[str, Any] | None:
    return _update(cfg, action_id, now=now, path=path, status=DONE, last_error="", result=detail[:MAX_DETAIL])


def fail(
    cfg: dict[str, Any],
    action_id: str,
    reason: str,
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    return _update(cfg, action_id, now=now, path=path, status=FAILED, last_error=str(reason)[:1000])


# --------------------------------------------------------------------------
# The planner's answer
# --------------------------------------------------------------------------
def _json_actions(raw: str) -> tuple[list[Any], str]:
    text = str(raw or "").strip()
    if not text:
        return [], "the model returned nothing"
    fenced = re.findall(r"```(?:json)?\s*(.*?)```", text, flags=re.IGNORECASE | re.DOTALL)
    candidates = [block.strip() for block in fenced] + [text]
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            start, end = candidate.find("["), candidate.rfind("]")
            if start < 0 or end <= start:
                continue
            try:
                parsed = json.loads(candidate[start : end + 1])
            except json.JSONDecodeError:
                continue
        if isinstance(parsed, dict):
            parsed = parsed.get("actions")
        if isinstance(parsed, list):
            return parsed, ""
    return [], "the model answer contained no JSON array of actions"


def parse_plan(
    raw: str,
    goals_file: goals_mod.GoalsFile,
    *,
    fallback_goal: str = "",
) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate a planner answer. Unknown or unsafe actions are refused."""
    rows, reason = _json_actions(raw)
    if reason:
        return [], [reason]
    if not rows:
        # A valid empty array is the model saying "nothing new". It is not an
        # unparseable answer and must not become an owner item.
        return [], []
    known = goals_file.by_id()
    accepted: list[dict[str, Any]] = []
    rejected: list[str] = []
    for index, row in enumerate(rows[:MAX_ACTIONS], start=1):
        if not isinstance(row, dict):
            rejected.append(f"action {index}: not an object")
            continue
        kind = str(row.get("kind") or "").strip().lower()
        if kind not in KINDS:
            rejected.append(f"action {index}: kind must be one of {', '.join(KINDS)}")
            continue
        goal = str(row.get("goal") or fallback_goal or "").strip()
        if goal not in known:
            rejected.append(f"action {index}: goal {goal!r} is not in {goals_file.path.name}")
            continue
        title = " ".join(str(row.get("title") or "").split())[:MAX_TITLE]
        if not title:
            rejected.append(f"action {index}: title is required")
            continue
        detail = " ".join(str(row.get("detail") or "").split())[:MAX_DETAIL]
        subject = " ".join(str(row.get("subject") or "").split())[:MAX_TITLE]
        if kind == "research" and not subject:
            subject = title
        accepted.append(
            {"kind": kind, "goal": goal, "title": title, "detail": detail, "subject": subject}
        )
    return accepted, rejected


def record_plan(
    cfg: dict[str, Any],
    raw: str,
    *,
    goals_file: goals_mod.GoalsFile | None = None,
    fallback_goal: str = "",
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Turn one planning answer into the durable action list.

    A model that answers in prose is not allowed to disappear. If no action can
    be validated, the raw answer is kept as one ``proposal`` so the owner sees
    the round's result instead of just another idle line.
    """
    moment = now or datetime.now(UTC)
    goals = goals_file or goals_mod.load(cfg)
    accepted, rejected = parse_plan(raw, goals, fallback_goal=fallback_goal)
    goal_id = fallback_goal if fallback_goal in goals.by_id() else (
        goals.goals[0].id if goals.goals else ""
    )
    recorded: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    for action in accepted:
        result = record(cfg, now=moment, path=path, **action)
        if not result.get("ok"):
            rejected.append(str(result.get("reason") or "record refused"))
            continue
        if result.get("duplicate"):
            duplicates.append(result["action"])
        else:
            recorded.append(result["action"])
    empty = not accepted and not rejected and bool(str(raw or "").strip())
    if not recorded and not duplicates and rejected and str(raw or "").strip() and goal_id:
        fallback = record(
            cfg,
            kind="proposal",
            goal=goal_id,
            title="Review the planning round",
            detail=str(raw).strip()[:MAX_DETAIL],
            source="planner_raw",
            now=moment,
            path=path,
        )
        if fallback.get("ok"):
            recorded.append(fallback["action"])
    return {
        "ok": bool(recorded or duplicates or empty),
        "empty": empty,
        "accepted": [item["id"] for item in recorded],
        "duplicates": [item["id"] for item in duplicates],
        "rejected": rejected,
        "actions": [*recorded, *duplicates],
        "reason": (
            "the model returned an empty action list"
            if empty
            else ("" if recorded or duplicates else (rejected[0] if rejected else "no action recorded"))
        ),
    }


# --------------------------------------------------------------------------
# Actions become ordinary queue jobs
# --------------------------------------------------------------------------
def jobs(
    cfg: dict[str, Any],
    goals_file: goals_mod.GoalsFile,
    *,
    path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """Open actions, shaped like queue jobs. Read-only."""
    known = goals_file.by_id()
    produced: list[dict[str, Any]] = []
    for action in open_actions(cfg, path=path):
        goal = str(action.get("goal") or "")
        if goal not in known:
            continue
        kind = str(action.get("kind") or "")
        if kind not in KINDS:
            continue
        payload = action.get("payload") or {}
        produced.append(
            {
                "id": f"initiative:{action['id']}",
                "kind": "initiative_action",
                "class": "analyse" if kind == "research" else "prepare",
                "title": str(action.get("title") or "an initiative action"),
                "value": 5.0,
                "age_hours": None,
                "score": 5.0,
                "payload": {
                    "action_id": action["id"],
                    "action_kind": kind,
                    "subject": str(payload.get("subject") or ""),
                },
                "tier": goals_mod.TIERS["capability"],
                "source": "initiative",
                "hygiene": "",
                "goal": goal,
                "needs_model": False,
                "agent": "",
                "task": "",
                "detail": str(action.get("detail") or ""),
            }
        )
    return produced


def execute(
    cfg: dict[str, Any],
    action_id: str,
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
    dossier: Any = None,
) -> dict[str, Any]:
    """Execute one action. Returns the worker's outcome shape."""
    moment = now or datetime.now(UTC)
    action = next((item for item in all_actions(cfg, path=path) if item.get("id") == action_id), None)
    if action is None:
        return {"action": "error", "ok": False, "detail": f"no action {action_id!r}"}
    if action.get("status") != OPEN:
        return {"action": "skipped", "ok": True, "detail": f"action is already {action.get('status')}"}
    kind = str(action.get("kind") or "")
    if kind == "proposal":
        result = needs_owner_mod.record(
            cfg,
            title=str(action.get("title") or "An initiative needs the owner"),
            detail=str(action.get("detail") or ""),
            kind="initiative_proposal",
            source=action_id,
        )
        if not result.get("ok"):
            fail(cfg, action_id, str(result.get("reason") or "owner item refused"), now=moment, path=path)
            return {"action": "error", "ok": False, "detail": str(result.get("reason") or "owner item refused")}
        complete(cfg, action_id, now=moment, path=path, detail=str((result.get("item") or {}).get("id") or ""))
        return {
            "action": "queued_for_owner",
            "ok": True,
            "detail": str((result.get("item") or {}).get("id") or ""),
        }
    if kind != "research":
        fail(cfg, action_id, f"unknown action kind {kind!r}", now=moment, path=path)
        return {"action": "error", "ok": False, "detail": f"unknown action kind {kind!r}"}
    research = _research()
    if research is None:
        return {"action": "skipped", "ok": True, "detail": "research unavailable"}
    if not research.enabled(cfg):
        # Do not let a disabled research path become a silent hourly loop. The
        # action closes as failed and the owner gets one deduplicated decision.
        reason = "research is disabled"
        fail(cfg, action_id, reason, now=moment, path=path)
        needs_owner_mod.record(
            cfg,
            title=f"Research is disabled: {action.get('title')}",
            detail=(
                "The planner proposed a research action, but `research.enabled` is "
                "false. Enable research or remove the action from the list."
            ),
            kind="research_disabled",
            source=action_id,
        )
        return {"action": "error", "ok": False, "detail": reason}
    subject = str((action.get("payload") or {}).get("subject") or action.get("title") or "")
    brief = (dossier or research.dossier)(cfg, subject, now=moment)
    if brief.get("ok"):
        sources = len(brief.get("sources") or [])
        detail = (
            f"{brief.get('status') or 'ok'}: {sources} source(s) -> "
            f"{brief.get('brief') or 'no brief path'}"
        )
        complete(cfg, action_id, now=moment, path=path, detail=detail)
        return {"action": "initiative_researched", "ok": True, "detail": detail}
    attempts = int(action.get("attempts") or 0) + 1
    reason = str(brief.get("reason") or "no source retrieved")
    if attempts >= MAX_ATTEMPTS:
        fail(cfg, action_id, reason, now=moment, path=path)
        needs_owner_mod.record(
            cfg,
            title=f"Research failed: {action.get('title')}",
            detail=f"{reason}\nThe action was closed after {attempts} attempt(s).",
            kind="research_failed",
            source=action_id,
        )
    else:
        _update(cfg, action_id, now=moment, path=path, attempts=attempts, last_error=reason)
    return {"action": "initiative_research_failed", "ok": False, "detail": reason}


def recent(
    cfg: dict[str, Any],
    *,
    limit: int = 10,
    path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """Safe history for a planning prompt: titles and outcomes, never details."""
    items = all_actions(cfg, path=path)
    items.sort(key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""))
    return [
        {
            "kind": str(item.get("kind") or ""),
            "goal": str(item.get("goal") or ""),
            "title": str(item.get("title") or ""),
            "status": str(item.get("status") or ""),
        }
        for item in items[-limit:]
    ]


def summary(cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    items = all_actions(cfg, path=path)
    counts = {status: 0 for status in STATUSES}
    for item in items:
        status = str(item.get("status") or "")
        if status in counts:
            counts[status] += 1
    return {
        "path": str(queue_path(cfg, path)),
        "counts": counts,
        "open": [item for item in items if item.get("status") == OPEN],
    }


def parse_action_id(job: dict[str, Any]) -> str:
    payload = job.get("payload") or {}
    return str(payload.get("action_id") or str(job.get("id") or "").removeprefix("initiative:"))


__all__ = [
    "DONE",
    "FAILED",
    "KINDS",
    "MAX_ACTIONS",
    "OPEN",
    "all_actions",
    "complete",
    "execute",
    "fail",
    "jobs",
    "open_actions",
    "parse_action_id",
    "parse_plan",
    "queue_path",
    "recent",
    "record",
    "record_plan",
    "summary",
]

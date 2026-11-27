"""What the owner is told, and how often. Formatting only, no model.

A pulse is only honest while a sprint is actually running: a 30-minute "Faraday
is working" message from a machine that has spent the hour idle teaches the owner
to ignore the channel. So:

* the daily digest is always scheduled at `daemon.telegram.digest_hour`;
* live-sprint pulses are opt-in (`daemon.telegram.routine_reports`), because a
  "working" message from an idle machine teaches the owner to ignore the
  channel;
* no news is not an error, and a missing run file is reported as `idle`, not as a
  crash.

The text is built from `current_run.json`, `daemon_state.json`, the budget and
`worker.overnight`, so a Telegram outage cannot be confused with a stalled
daemon and a stalled daemon cannot look busy.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import budget as budget_mod
from . import config as config_mod
from . import goals as goals_mod
from . import worker as worker_mod
from .notify import Notifier, NotifyError

RUN_NAME = "current_run.json"
PULSE_STATES = ("working", "verifying", "starting")


def run_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else config_mod.data_dir(cfg) / RUN_NAME


def load_run(
    cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None
) -> dict[str, Any]:
    """The projection, or an explicit idle record. Never authoritative."""
    target = run_path(cfg, path)
    try:
        parsed = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "idle", "reason": f"no run file at {target}"}
    return parsed if isinstance(parsed, dict) else {"status": "idle", "reason": "unreadable run file"}


def run_is_live(run: dict[str, Any], *, now: datetime | None = None, ttl_s: float = 900.0) -> bool:
    """A stale `working` is a dead sprint, not a busy one."""
    if str(run.get("status") or "").lower() not in PULSE_STATES:
        return False
    stamp = str(run.get("heartbeat_at") or run.get("started_at") or "")
    if not stamp:
        return False
    try:
        when = datetime.fromisoformat(stamp)
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) - when <= timedelta(seconds=ttl_s)


# --------------------------------------------------------------------------
# Cadence
# --------------------------------------------------------------------------
def parse_stamp(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def cadence(
    cfg: dict[str, Any],
    *,
    now: datetime,
    run: dict[str, Any],
    last_pulse_at: Any = None,
    last_digest_at: Any = None,
) -> str | None:
    """`pulse`, `digest`, or nothing. Pure enough to test with a fixed clock."""
    telegram = config_mod.get(cfg, "daemon", "telegram", default={}) or {}
    interval = float(telegram.get("pulse_interval_s", 1800))
    hour = int(telegram.get("digest_hour", 6))
    local = budget_mod.local_now(cfg, now)

    # `now` must be the same clock the caller used, or a fixed-clock test (and a
    # replayed journal entry) is judged against the wall clock instead.
    if run_is_live(run, now=now):
        if not bool(telegram.get("routine_reports", False)):
            return None
        last = parse_stamp(last_pulse_at)
        if last is None or (now - last).total_seconds() >= interval:
            return "pulse"
        return None

    if not budget_mod.after_hour(local, hour):
        return None
    last_digest = parse_stamp(last_digest_at)
    if last_digest is not None and budget_mod.local_now(cfg, last_digest).date() == local.date():
        return None
    return "digest"


# --------------------------------------------------------------------------
# Text
# --------------------------------------------------------------------------
def _minutes(value: Any) -> str:
    try:
        return f"{float(value):.0f}"
    except (TypeError, ValueError):
        return "?"


def format_pulse(
    run: dict[str, Any],
    budget_state: dict[str, Any],
    *,
    cap: float = budget_mod.DEFAULT_DAILY_MINUTES,
    temp_c: float | None = None,
) -> str:
    """The dispatch from docs/DAEMON.md section 7, with real numbers only."""
    status = str(run.get("status") or "working").lower()
    icon = {"working": "🟢", "verifying": "🔵", "starting": "🟡"}.get(status, "🟢")
    spent = budget_mod.spent_minutes(budget_state, str(budget_state.get("day") or ""))
    head = f"{icon} Faraday pulse — {status} ({_minutes(spent)}/{_minutes(cap)} GPU min today"
    if temp_c is not None:
        head += f" | {temp_c:.0f}C"
    elif budget_state.get("last_temp_c") is not None:
        head += f" | {float(budget_state['last_temp_c']):.0f}C"
    head += ")"

    lines = [head]
    if run.get("task_title"):
        lines.append(f"Task: {run['task_title']}")
    if run.get("why_chosen"):
        lines.append(f"Why: {run['why_chosen']}")
    if run.get("step"):
        lines.append(f"Progress: {run['step']}")
    if run.get("branch"):
        lines.append(f"Branch: `{run['branch']}`")
    if run.get("next_update"):
        lines.append(f"Next: {run['next_update']}")
    elif run.get("sprint_id"):
        lines.append(f"Sprint: {run['sprint_id']}")
    return "\n".join(lines)


def format_digest(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    run: dict[str, Any] | None = None,
    budget_state: dict[str, Any] | None = None,
    goals_status: dict[str, Any] | None = None,
    journal: str | os.PathLike[str] | None = None,
    overnight: dict[str, Any] | None = None,
) -> str:
    """The one daily message. Counts and warnings, not adjectives."""
    moment = now or datetime.now(UTC)
    state = budget_state if budget_state is not None else budget_mod.load_state(cfg)
    cap = budget_mod.daily_cap(cfg)
    spent = budget_mod.spent_minutes(state, budget_mod.local_day(cfg, moment))
    counts = overnight if overnight is not None else worker_mod.overnight(cfg, path=journal)
    goals_info = goals_status if goals_status is not None else goals_mod.status(cfg, now=moment)
    active = run if run is not None else load_run(cfg)

    lines = [
        f"Faraday digest — {budget_mod.local_now(cfg, moment).date().isoformat()}",
        (
            f"Worker: {counts['ticks']} tick(s), {counts['executed']} action(s), "
            f"{counts['owner_items']} for you, {counts['errors']} error(s)"
        ),
        f"GPU: {_minutes(spent)}/{_minutes(cap)} min today (measured)"
        if state.get("measured")
        else f"GPU: {_minutes(spent)}/{_minutes(cap)} min today (unmeasured at last sample)",
        f"Goals: {goals_info.get('scorable', 0)} scorable, mode {goals_info.get('mode')}",
    ]
    if goals_info.get("warnings"):
        first = goals_info["warnings"][0]
        lines.append(f"Goals file: line {first.get('line')}: {first.get('message')}")
    unmeasured = [
        row
        for row in goals_info.get("goals") or []
        if (row.get("measurement") or {}).get("measured") is False
    ]
    if unmeasured:
        lines.append(
            f"Not measured yet: {', '.join(row['id'] for row in unmeasured[:3])}"
            + (" …" if len(unmeasured) > 3 else "")
        )
    if str(active.get("status") or "idle").lower() in PULSE_STATES:
        lines.append(f"Running: {active.get('task_title') or active.get('sprint_id') or 'a sprint'}")
    else:
        lines.append("Sprints: idle")
    return "\n".join(lines)


def build(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    kind: str | None = None,
    run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Decide the message (if any) and compose it. Delivery is separate."""
    moment = now or datetime.now(UTC)
    state = budget_mod.load_state(cfg)
    active = run if run is not None else load_run(cfg)
    chosen = kind
    if chosen not in ("pulse", "digest", None):
        raise ValueError(f"unknown telemetry kind {chosen!r}")
    if chosen is None:
        telegram = config_mod.get(cfg, "daemon", "telegram", default={}) or {}
        chosen = cadence(
            cfg,
            now=moment,
            run=active,
            last_pulse_at=telegram.get("_last_pulse_at"),
            last_digest_at=telegram.get("_last_digest_at"),
        )
    if chosen == "pulse":
        text = format_pulse(
            active,
            state,
            cap=budget_mod.daily_cap(cfg),
            temp_c=(state.get("last_temp_c") if isinstance(state.get("last_temp_c"), (int, float)) else None),
        )
    elif chosen == "digest":
        text = format_digest(cfg, now=moment, run=active, budget_state=state)
    else:
        text = ""
    return {"ok": True, "kind": chosen or "none", "text": text}


def deliver(
    cfg: dict[str, Any], text: str, *, notifier: Notifier | None = None
) -> dict[str, Any]:
    if not text:
        return {"ok": True, "sent": False, "reason": "nothing to send"}
    if notifier is None:
        from .notify import TelegramNotifier

        try:
            notifier = TelegramNotifier.from_env()
        except NotifyError as exc:
            return {"ok": False, "sent": False, "reason": str(exc)}
    try:
        notifier.send(text)
    except NotifyError as exc:
        return {"ok": False, "sent": False, "reason": str(exc)}
    return {"ok": True, "sent": bool(getattr(notifier, "delivers", True)), "reason": ""}

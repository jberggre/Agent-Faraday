"""D8: Unified Morning Brief v2 — account triage, calendar, job results, needs_owner, infra health, Draft-only replies.

The brief is built on demand (``build_morning_brief``) and delivered once per day
at a configurable ``morning_time`` via ``deliver_morning_brief_if_due``.  Suggested
replies are persisted as **Outbox Drafts only** — never sent until the owner approves
them under D4.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from .brief import build_brief


# --------------------------------------------------------------------------- helpers

def _data_dir(cfg: dict[str, Any]) -> Path:
    """Resolve the data directory from *cfg*."""
    paths_cfg = (cfg.get("paths") or {})
    raw = paths_cfg.get("data_dir") or cfg.get("data_dir")
    if raw:
        return Path(raw)
    return config_mod.data_dir(cfg)


def _atomic_write(path: Path, content: str) -> None:
    """Write *content* atomically via a temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    closed = False
    try:
        os.write(fd, content.encode("utf-8"))
        os.fsync(fd)
        os.close(fd)
        closed = True
        os.replace(tmp, str(path))
    except BaseException:
        if not closed:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def load_latest_brief(cfg: dict[str, Any]) -> dict[str, Any] | None:
    """Read ``<data_dir>/morning_brief_latest.json``; returns ``None`` if absent or invalid."""
    data_dir = _data_dir(cfg)
    path = data_dir / "morning_brief_latest.json"
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
        if isinstance(data, dict):
            return data
        return None
    except (json.JSONDecodeError, OSError):
        return None


# ------------------------------------------------------------------- build_morning_brief

def build_morning_brief(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    account_watch: dict[str, Any] | None = None,
    calendar_events: list[dict[str, Any]] | None = None,
    findings: list[Any] | None = None,
    suggested_replies: list[dict[str, Any]] | None = None,
    outbox_db: Path | None = None,
) -> dict[str, Any]:
    """Build a unified Morning Brief and persist it atomically.

    Returns the full JSON document with keys ``at``, ``date``, ``text``,
    ``draft_ids`` and ``counts``.
    """
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)

    data_dir = _data_dir(cfg)

    # 1. Recent job runs (latest 5).
    from .jobs.runner import list_job_runs

    job_runs = list_job_runs(cfg)[-5:]

    # 2. Open needs_owner items.
    from .needs_owner import open_items as open_needs_owner

    needs_owner_items = open_needs_owner(cfg)

    # 3. Account watch data (latest or passed explicitly).
    if account_watch is None:
        latest_path = data_dir / "account_watch_latest.json"
        if latest_path.is_file():
            try:
                account_watch = json.loads(latest_path.read_text(encoding="utf-8"))
                if not isinstance(account_watch, dict):
                    account_watch = None
            except (json.JSONDecodeError, OSError):
                account_watch = None
        if account_watch is None:
            account_watch = {}

    needs_attention = account_watch.get("needs_attention") or []
    quiet_threads = account_watch.get("quiet_threads") or []
    calendar_conflicts = account_watch.get("calendar_conflicts") or []

    # 4. Infra health text.
    infra_text = build_brief(persona="nebula", findings=findings or ())

    # 5. Outbox Drafts for suggested replies (DRAFT ONLY — never send).
    draft_ids: list[str] = []
    if suggested_replies:
        from .outbox import Outbox

        box = Outbox(path=outbox_db)
        for reply in suggested_replies:
            try:
                draft = box.create(**reply, source="model", run_id="morning_brief")
                draft_ids.append(draft.id)
            except Exception:  # noqa: BLE001,S110 - bad reply → skip silently
                pass  # intentionally silent; a bad reply must not block the brief

    # 6. Compose the brief text.
    lines: list[str] = [infra_text, ""]

    # Account triage
    if needs_attention:
        lines.append("Account triage:")
        for item in needs_attention:
            title = item.get("title", "")
            reason = item.get("reason", "")
            lines.append(f"  - {title}: {reason}")
        lines.append("")

    if quiet_threads:
        lines.append("Quiet threads (no reply):")
        for t in quiet_threads:
            subject = t.get("subject", t.get("id", ""))
            lines.append(f"  - {subject}")
        lines.append("")

    if calendar_conflicts:
        lines.append("Calendar conflicts:")
        for c in calendar_conflicts:
            first_title = c.get("first", {}).get("title", "Event")
            second_title = c.get("second", {}).get("title", "Event")
            lines.append(f"  - {first_title} overlaps {second_title}")
        lines.append("")

    # Today's calendar events
    if calendar_events:
        lines.append("Today's calendar:")
        for ev in calendar_events:
            title = ev.get("title", "")
            start = ev.get("start", "")
            lines.append(f"  - {title} at {start}")
        lines.append("")

    # Recent job results
    if job_runs:
        lines.append("Recent jobs:")
        for run in job_runs:
            title = run.get("title", "")
            status = run.get("status", "")
            summary = run.get("summary", "")
            lines.append(f"  - {title}: {status} — {summary}")
        lines.append("")

    # Open needs_owner decisions
    if needs_owner_items:
        lines.append("Needs your decision:")
        for item in needs_owner_items:
            title = item.get("title", "")
            detail = item.get("detail", "")
            lines.append(f"  - {title}: {detail}")
        lines.append("")

    # Drafts note
    if draft_ids:
        lines.append(
            f"Drafts prepared: {len(draft_ids)} (unsent until approved)"
        )
        lines.append("")

    brief_text = "\n".join(lines)

    # 7. Persist atomically.
    counts = {
        "needs_attention": len(needs_attention),
        "quiet_threads": len(quiet_threads),
        "calendar_conflicts": len(calendar_conflicts),
        "calendar_events": len(calendar_events or []),
        "job_runs": len(job_runs),
        "needs_owner": len(needs_owner_items),
        "drafts": len(draft_ids),
    }

    brief_doc = {
        "at": moment.isoformat(),
        "date": moment.date().isoformat(),
        "text": brief_text,
        "draft_ids": draft_ids,
        "counts": counts,
    }

    latest_path = data_dir / "morning_brief_latest.json"
    _atomic_write(latest_path, json.dumps(brief_doc, indent=2))

    return brief_doc


# ---------------------------------------------------------------- deliver_morning_brief_if_due

def deliver_morning_brief_if_due(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    notifier=None,
    push_callback=None,
    outbox_db: Path | None = None,
    **brief_kwargs: Any,
) -> dict[str, Any]:
    """Deliver the Morning Brief once per day at *morning_time*.

    Returns ``{"delivered": True, "brief": brief_doc}`` or
    ``{"delivered": False, "reason": ..., "brief": brief_doc}``.
    """
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)

    # Parse morning_time.
    brief_cfg = cfg.get("brief") or {}
    morning_time_str = str(brief_cfg.get("morning_time") or "07:00").strip()
    try:
        parts = morning_time_str.split(":")
        target_h, target_m = int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        target_h, target_m = 7, 0

    # Before schedule?
    if moment.hour * 60 + moment.minute < target_h * 60 + target_m:
        return {"delivered": False, "reason": "before_schedule"}

    # Already sent today?
    data_dir = _data_dir(cfg)
    state_path = data_dir / "morning_brief_state.json"
    try:
        prev = json.loads(state_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        prev = {}

    last_sent_date = prev.get("last_sent_date", "")
    if last_sent_date == moment.date().isoformat():
        return {"delivered": False, "reason": "already_sent_today"}

    # Build the brief.
    brief_doc = build_morning_brief(cfg, now=moment, outbox_db=outbox_db, **brief_kwargs)

    # Send via proactive ping.
    from .proactive_pings import send_proactive_ping

    ping_res = send_proactive_ping(
        "finished",
        title="Morning brief",
        detail=brief_doc["text"],
        cfg=cfg,
        now=moment,
        notifier=notifier,
        push_callback=push_callback,
    )

    if ping_res.get("sent"):
        # Record last_sent_date atomically.
        state = {"last_sent_date": moment.date().isoformat()}
        _atomic_write(state_path, json.dumps(state, indent=2))
        return {"delivered": True, "brief": brief_doc}

    return {
        "delivered": False,
        "reason": ping_res.get("reason", "not_sent"),
        "brief": brief_doc,
    }

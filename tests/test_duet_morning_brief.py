"""D8: Morning Brief v2 joining account triage, calendar, job results, needs_owner, infra health, and Draft-only replies."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import yaml

from faraday_ops import needs_owner as needs_owner_mod
from tests.conftest import repo_config_file
from faraday_ops.health import Finding, Severity
from faraday_ops.jobs.runner import run_job
from faraday_ops.morning_brief import (
    build_morning_brief,
    deliver_morning_brief_if_due,
    load_latest_brief,
)
from faraday_ops.outbox import Outbox
from faraday_ops.workbench.settings import FIELDS


class _SpyNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


def test_build_morning_brief_joins_all_five_sources_and_creates_drafts_only(tmp_path: Path):
    cfg = {
        "paths": {"data_dir": str(tmp_path)},
        "data_dir": str(tmp_path),
        "brief": {"morning_time": "07:00"},
    }
    now = datetime(2026, 12, 4, 7, 5, tzinfo=UTC)

    # Seed a job run and a needs_owner item under tmp_path.
    run_job(
        {"id": "j1", "kind": "day", "title": "Revenue summary", "schedule": "daily", "gate_mode": "shadow", "count_gpu": False},
        cfg,
        executor=lambda job, *, shadow, seat: {"ok": True, "summary": "Weekly revenue up 12%"},
        gpu_gate=lambda c: (True, "ok"),
        now=now,
    )
    needs_owner_mod.record(cfg, title="Approve vendor quote", detail="Needs sign-off", kind="decision", source="test")

    outbox_db = tmp_path / "outbox.db"
    brief_doc = build_morning_brief(
        cfg,
        now=now,
        account_watch={
            "needs_attention": [{"title": "Vendor renewal", "reason": "Due today"}],
            "quiet_threads": [{"id": "t1", "subject": "Unpaid invoice #104"}],
            "calendar_conflicts": [{"first": {"title": "Standup"}, "second": {"title": "Client call"}}],
        },
        calendar_events=[{"title": "Standup", "start": "2026-12-04T09:00:00+00:00"}],
        findings=[Finding(check="disk", severity=Severity.OK, detail="42% used")],
        suggested_replies=[
            {
                "account": "main",
                "from_address": "owner@example.com",
                "to": ["vendor@example.com"],
                "subject": "Re: Vendor renewal",
                "body": "Hi, thanks for the reminder. Let's review Tuesday.",
            }
        ],
        outbox_db=outbox_db,
    )

    text = brief_doc["text"]
    assert "Vendor renewal" in text
    assert "Unpaid invoice #104" in text
    assert "Standup" in text
    assert "Revenue summary" in text
    assert "Approve vendor quote" in text
    assert "All 1 check passing" in text or "Overall: ok" in text

    # Suggested replies MUST exist in Outbox as Draft ONLY — never sent!
    assert len(brief_doc["draft_ids"]) == 1
    box = Outbox(outbox_db)
    draft = box.get(brief_doc["draft_ids"][0])
    assert draft is not None
    assert draft.state == "draft"
    assert draft.subject == "Re: Vendor renewal"

    # Latest brief persisted for the App.
    loaded = load_latest_brief(cfg)
    assert loaded is not None
    assert loaded["draft_ids"] == brief_doc["draft_ids"]


def test_deliver_morning_brief_respects_schedule_and_sends_once_per_day(tmp_path: Path):
    cfg = {
        "paths": {"data_dir": str(tmp_path)},
        "data_dir": str(tmp_path),
        "brief": {"morning_time": "07:00"},
        "notifications": {"quiet_hours": "22:00-07:00"},
    }
    spy = _SpyNotifier()

    # 06:30 -> before scheduled morning_time, does not send.
    early = deliver_morning_brief_if_due(
        cfg,
        now=datetime(2026, 12, 4, 6, 30, tzinfo=UTC),
        notifier=spy,
        outbox_db=tmp_path / "outbox.db",
    )
    assert early["delivered"] is False
    assert spy.messages == []

    # 07:05 -> delivers once via D6 proactive ping.
    due = deliver_morning_brief_if_due(
        cfg,
        now=datetime(2026, 12, 4, 7, 5, tzinfo=UTC),
        notifier=spy,
        outbox_db=tmp_path / "outbox.db",
    )
    assert due["delivered"] is True
    assert len(spy.messages) == 1

    # 07:30 same day -> already sent today, does not re-send!
    again = deliver_morning_brief_if_due(
        cfg,
        now=datetime(2026, 12, 4, 7, 30, tzinfo=UTC),
        notifier=spy,
        outbox_db=tmp_path / "outbox.db",
    )
    assert again["delivered"] is False
    assert len(spy.messages) == 1


def test_config_and_settings_declare_morning_brief_time():
    cfg = yaml.safe_load(repo_config_file().read_text(encoding="utf-8"))
    assert cfg["brief"]["morning_time"] == "07:00"
    assert "brief.morning_time" in FIELDS

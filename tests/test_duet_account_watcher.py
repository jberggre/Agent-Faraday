"""D7: Account watcher (read-only every N hours, local-only triage, quiet threads, calendar conflicts, due commitments)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from faraday_ops import commitments as commitments_mod
from tests.conftest import repo_config_file
from faraday_ops.account_watcher import (
    find_calendar_conflicts,
    find_quiet_threads,
    triage_with_local_model,
    watch_accounts_tick,
)
from faraday_ops.workbench.settings import FIELDS


class _SpyNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


def test_find_calendar_conflicts_detects_overlaps_and_ignores_back_to_back():
    events = [
        {"id": "e1", "title": "Standup", "start": "2026-12-04T09:00:00+00:00", "end": "2026-12-04T10:00:00+00:00"},
        {"id": "e2", "title": "Client call", "start": "2026-12-04T09:30:00+00:00", "end": "2026-12-04T10:30:00+00:00"},
        {"id": "e3", "title": "Lunch", "start": "2026-12-04T10:30:00+00:00", "end": "2026-12-04T11:30:00+00:00"},
    ]
    conflicts = find_calendar_conflicts(events)
    assert len(conflicts) == 1
    assert {conflicts[0]["first"]["id"], conflicts[0]["second"]["id"]} == {"e1", "e2"}


def test_find_quiet_threads_flags_unanswered_owner_messages():
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    threads = [
        {"id": "t1", "subject": "Invoice #104", "last_sender_is_owner": True, "last_message_at": (now - timedelta(days=5)).isoformat()},
        {"id": "t2", "subject": "Recent note", "last_sender_is_owner": True, "last_message_at": (now - timedelta(days=1)).isoformat()},
        {"id": "t3", "subject": "They replied", "last_sender_is_owner": False, "last_message_at": (now - timedelta(days=6)).isoformat()},
    ]
    quiet = find_quiet_threads(threads, now=now, quiet_days=3)
    assert [t["id"] for t in quiet] == ["t1"]


def test_triage_refuses_cloud_models_and_non_loopback_hosts():
    with pytest.raises(ValueError, match="local"):
        triage_with_local_model(
            {"messages": [{"subject": "Private mail"}]},
            cfg={"models": {"local_ollama_host": "http://127.0.0.1:11434", "roster": {"dispatcher": {"model": "claude-sonnet-4-6"}}}},
            local_call=lambda model, prompt: '{"needs_attention": []}',
        )
    with pytest.raises(ValueError, match="loopback|local"):
        triage_with_local_model(
            {"messages": [{"subject": "Private mail"}]},
            cfg={"models": {"local_ollama_host": "https://api.example.com", "roster": {"dispatcher": {"model": "gemma4:12b"}}}},
            local_call=lambda model, prompt: '{"needs_attention": []}',
        )


def test_watch_accounts_tick_honors_interval_read_only_and_delivers_due_commitments(tmp_path: Path):
    db_path = tmp_path / "commitments.db"
    now = datetime(2026, 12, 4, 14, 0, tzinfo=UTC)
    commitments_mod.add_commitment(
        db_path,
        "Send revised quote to Acme",
        due_at=(now - timedelta(hours=1)).isoformat(),
        now=now - timedelta(days=1),
    )

    cfg = {
        "paths": {"data_dir": str(tmp_path)},
        "accounts": {"watch_interval_hours": 3, "quiet_thread_days": 3},
        "notifications": {"quiet_hours": ""},
        "models": {"local_ollama_host": "http://127.0.0.1:11434", "roster": {"dispatcher": {"model": "gemma4:12b"}}},
    }
    reader_calls: list[bool] = []
    spy = _SpyNotifier()

    def _reader(*, read_only: bool = True) -> dict:
        reader_calls.append(read_only)
        return {
            "messages": [{"id": "m1", "subject": "Urgent: vendor renewal"}],
            "threads": [{"id": "t1", "subject": "Unpaid invoice", "last_sender_is_owner": True, "last_message_at": (now - timedelta(days=4)).isoformat()}],
            "events": [
                {"id": "e1", "title": "Design", "start": "2026-12-04T15:00:00+00:00", "end": "2026-12-04T16:00:00+00:00"},
                {"id": "e2", "title": "Ops", "start": "2026-12-04T15:30:00+00:00", "end": "2026-12-04T16:30:00+00:00"},
            ],
        }

    res1 = watch_accounts_tick(
        cfg,
        now=now,
        reader=_reader,
        local_call=lambda model, prompt: '{"needs_attention": [{"title": "Vendor renewal", "reason": "Due today"}]}',
        notifier=spy,
        commitments_db=db_path,
    )
    assert res1["ran"] is True
    assert reader_calls == [True]
    assert len(res1["quiet_threads"]) == 1
    assert len(res1["calendar_conflicts"]) == 1
    assert len(res1["needs_attention"]) >= 1
    assert len(res1["due_commitments_delivered"]) == 1
    assert any("Send revised quote to Acme" in m for m in spy.messages)

    # 1 hour later -> interval not elapsed, skipped!
    res2 = watch_accounts_tick(cfg, now=now + timedelta(hours=1), reader=_reader, local_call=lambda m, p: '{"needs_attention": []}', notifier=spy, commitments_db=db_path)
    assert res2["ran"] is False
    assert reader_calls == [True]

    # 4 hours later -> runs again, but already-delivered commitment is not spammed again!
    prev_msgs = len(spy.messages)
    res3 = watch_accounts_tick(cfg, now=now + timedelta(hours=4), reader=_reader, local_call=lambda m, p: '{"needs_attention": []}', notifier=spy, commitments_db=db_path)
    assert res3["ran"] is True
    assert reader_calls == [True, True]
    assert res3["due_commitments_delivered"] == []
    assert len(spy.messages) == prev_msgs


def test_watch_accounts_tick_skips_local_model_when_payload_is_empty(tmp_path: Path):
    now = datetime(2026, 12, 4, 14, 0, tzinfo=UTC)
    cfg = {
        "paths": {"data_dir": str(tmp_path)},
        "accounts": {"watch_interval_hours": 3, "quiet_thread_days": 3},
        "notifications": {"quiet_hours": ""},
    }
    calls: list[tuple[str, str]] = []

    def _local_call(model: str, prompt: str) -> str:
        calls.append((model, prompt))
        return '{"needs_attention": []}'

    res = watch_accounts_tick(
        cfg,
        now=now,
        local_call=_local_call,
        commitments_db=tmp_path / "commitments.db",
    )
    assert res["ran"] is True
    assert res["needs_attention"] == []
    assert calls == []


def test_config_and_settings_declare_account_watch_interval():
    cfg = yaml.safe_load(repo_config_file().read_text(encoding="utf-8"))
    assert int(cfg["accounts"]["watch_interval_hours"]) == 3
    assert int(cfg["accounts"]["quiet_thread_days"]) == 3
    assert "accounts.watch_interval_hours" in FIELDS
    assert "accounts.quiet_thread_days" in FIELDS

"""D6: Proactive pings (finished, needs_decision, blocked) with quiet hours and PWA push hook."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from faraday_ops.proactive_pings import (
    flush_deferred_pings,
    in_quiet_hours,
    send_proactive_ping,
)
from faraday_ops.safety.outbound_guard import OutboundBlockedError
from faraday_ops.workbench.settings import FIELDS

from tests.conftest import repo_config_file


class _SpyNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


def test_in_quiet_hours_handles_overnight_and_daytime_windows():
    assert in_quiet_hours(datetime(2026, 12, 4, 23, 30, tzinfo=UTC), "22:00-07:00") is True
    assert in_quiet_hours(datetime(2026, 12, 4, 6, 45, tzinfo=UTC), "22:00-07:00") is True
    assert in_quiet_hours(datetime(2026, 12, 4, 9, 0, tzinfo=UTC), "22:00-07:00") is False
    assert in_quiet_hours(datetime(2026, 12, 4, 12, 15, tzinfo=UTC), "12:00-13:00") is True
    assert in_quiet_hours(datetime(2026, 12, 4, 23, 30, tzinfo=UTC), "") is False


def test_send_proactive_ping_delivers_all_three_kinds_and_push_hook(tmp_path: Path):
    cfg = {"paths": {"data_dir": str(tmp_path)}, "notifications": {"quiet_hours": "22:00-07:00"}}
    spy = _SpyNotifier()
    pushed: list[dict] = []
    daytime = datetime(2026, 12, 4, 14, 0, tzinfo=UTC)

    for kind, expected_label in (
        ("finished", "Finished"),
        ("needs_decision", "Needs your decision"),
        ("blocked", "Blocked"),
    ):
        res = send_proactive_ping(
            kind,
            title="Invoice job",
            detail="2 drafts ready",
            cfg=cfg,
            now=daytime,
            notifier=spy,
            push_callback=lambda payload: pushed.append(payload),
        )
        assert res["sent"] is True
        assert expected_label in spy.messages[-1]
        assert pushed[-1]["kind"] == kind


def test_quiet_hours_defers_and_flushes_when_window_ends(tmp_path: Path):
    cfg = {"paths": {"data_dir": str(tmp_path)}, "notifications": {"quiet_hours": "22:00-07:00"}}
    spy = _SpyNotifier()
    night = datetime(2026, 12, 4, 23, 15, tzinfo=UTC)
    morning = datetime(2026, 12, 5, 7, 15, tzinfo=UTC)

    res = send_proactive_ping("finished", title="Nightly audit", detail="All clean", cfg=cfg, now=night, notifier=spy)
    assert res["sent"] is False
    assert res["deferred"] is True
    assert res["reason"] == "quiet_hours"
    assert spy.messages == []

    # Still quiet at 06:00 -> does not flush yet.
    flushed_early = flush_deferred_pings(cfg, now=datetime(2026, 12, 5, 6, 0, tzinfo=UTC), notifier=spy)
    assert flushed_early == 0
    assert spy.messages == []

    # Morning 07:15 -> flushes cleanly!
    flushed = flush_deferred_pings(cfg, now=morning, notifier=spy)
    assert flushed == 1
    assert len(spy.messages) == 1
    assert "Nightly audit" in spy.messages[0]


def test_proactive_ping_is_blocked_by_d2_outbound_guard(tmp_path: Path):
    cfg = {"paths": {"data_dir": str(tmp_path)}, "notifications": {"quiet_hours": ""}}
    spy = _SpyNotifier()
    with pytest.raises(OutboundBlockedError):
        send_proactive_ping(
            "finished",
            title="Card test",
            detail="Card 4242-4242-4242-4242",
            cfg=cfg,
            now=datetime(2026, 12, 4, 14, 0, tzinfo=UTC),
            notifier=spy,
        )
    assert spy.messages == []


def test_config_and_settings_declare_quiet_hours():
    cfg = yaml.safe_load(repo_config_file().read_text(encoding="utf-8"))
    assert "quiet_hours" in cfg["notifications"]
    assert cfg["notifications"]["proactive_pings"]["enabled"] is True
    assert "notifications.quiet_hours" in FIELDS
    assert "notifications.proactive_pings.enabled" in FIELDS

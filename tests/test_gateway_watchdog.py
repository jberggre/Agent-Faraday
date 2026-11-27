"""One alert per failing edge, one recovery, silence while steady."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from faraday_ops import gateway
from faraday_ops import gateway_watchdog as wd

MOMENT = datetime(2026, 11, 25, 20, 0, tzinfo=UTC)


class Channel:
    delivers = True

    def __init__(self) -> None:
        self.messages: list[str] = []
        self.last_message_id: int | None = 4242

    def send(self, text: str) -> None:
        self.messages.append(text)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("FARADAY_TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("FARADAY_TELEGRAM_CHAT_ID", raising=False)
    (tmp_path / "data").mkdir()
    return tmp_path


def cfg(tmp_path):
    return {"offload": {"secrets_file": str(tmp_path / "no-secrets.env")}}


def write_poll(cfg_value, when: datetime) -> None:
    gateway.save_state(
        gateway.state_path(cfg_value), {"last_poll_at": when.isoformat(), "offset": 10}
    )


def test_a_healthy_gateway_sends_nothing(tmp_path):
    config = cfg(tmp_path)
    write_poll(config, MOMENT - timedelta(seconds=10))
    channel = Channel()

    result = wd.run(config, now=MOMENT, active=True, notifier=channel)

    assert result["ok"] is True
    assert result["alerted"] is False
    assert channel.messages == []


def test_an_inactive_unit_alerts_once_with_the_reason(tmp_path):
    config = cfg(tmp_path)
    write_poll(config, MOMENT - timedelta(seconds=10))
    channel = Channel()

    first = wd.run(config, now=MOMENT, active=False, notifier=channel)
    second = wd.run(config, now=MOMENT + timedelta(seconds=60), active=False, notifier=channel)

    assert first["alerted"] is True
    assert first["message_id"] == 4242
    assert "not active" in channel.messages[0]
    assert second["alerted"] is False
    assert len(channel.messages) == 1


def test_a_stale_poll_alerts_even_when_the_unit_is_active(tmp_path):
    config = cfg(tmp_path)
    write_poll(config, MOMENT - timedelta(seconds=300))
    channel = Channel()

    result = wd.run(config, now=MOMENT, active=True, notifier=channel)

    assert result["alerted"] is True
    assert "300s ago" in channel.messages[0]


def test_recovery_is_announced_once_then_silent(tmp_path):
    config = cfg(tmp_path)
    write_poll(config, MOMENT - timedelta(seconds=300))
    channel = Channel()
    wd.run(config, now=MOMENT, active=False, notifier=channel)

    write_poll(config, MOMENT + timedelta(seconds=70))
    recovered = wd.run(config, now=MOMENT + timedelta(seconds=90), active=True, notifier=channel)
    again = wd.run(config, now=MOMENT + timedelta(seconds=150), active=True, notifier=channel)

    assert recovered["recovered"] is True
    assert "recovered" in channel.messages[-1]
    assert again["recovered"] is False
    assert len(channel.messages) == 2


def test_a_different_fault_class_is_a_new_edge(tmp_path):
    config = cfg(tmp_path)
    write_poll(config, MOMENT - timedelta(seconds=10))
    channel = Channel()

    inactive = wd.run(config, now=MOMENT, active=False, notifier=channel)
    stale = wd.run(config, now=MOMENT + timedelta(seconds=200), active=True, notifier=channel)

    assert inactive["alerted"] is True
    assert stale["alerted"] is True
    assert len(channel.messages) == 2


def test_a_missing_channel_is_reported_not_raised(tmp_path):
    config = cfg(tmp_path)
    write_poll(config, MOMENT - timedelta(seconds=300))

    result = wd.run(config, now=MOMENT, active=False)

    assert result["ok"] is False
    assert "not sent" in result["reason"]


def test_a_planned_restart_is_not_an_outage():
    assert wd._alive("active") is True
    assert wd._alive("activating") is True
    assert wd._alive("failed") is False
    assert wd._alive("inactive") is False

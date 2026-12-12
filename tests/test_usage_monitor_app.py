"""Dashboard -> Usage shows the built-in monitor, and Check now asks every connected provider once."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from faraday_ops import usage_widget
from faraday_ops.usage_monitor import monitor
from faraday_ops.usage_monitor.codemode.model import ProviderUsage, UsageWindow
from faraday_ops.workbench import usage_hub

NOW = datetime.now(UTC)


def cfg(**settings):
    return {
        "offload": {
            "enabled": True,
            "providers": [
                {"name": "claude", "mode": "batch", "family": "anthropic", "command": ["claude", "{prompt}"]},
                {"name": "copilot", "mode": "batch", "family": "github", "command": ["copilot", "{prompt}"]},
            ],
        },
        "usage_monitor": dict(settings),
    }


def fetch(spec):
    return ProviderUsage(spec["id"], spec["label"],
                         windows=[UsageWindow("Session · 5h", percent=25.0, resets_at=NOW + timedelta(minutes=30))])


def test_the_usage_page_shows_how_the_monitor_checks_and_when_it_last_did():
    monitor.check(cfg(), ["claude"], reason="startup", fetch=fetch, now=NOW)
    usage_widget.reset()
    snap = usage_hub.snapshot(cfg())
    status = snap["monitor"]
    assert status["enabled"] is True
    assert status["last_reason"] == "startup"
    assert status["checked"] == ["claude", "copilot"]
    assert status["settings"]["auto_ping"] is False
    row = next(row for row in snap["rows"] if row["id"] == "codemode:claude")
    assert row["source"] == "Usage monitor"
    assert snap["codemode"]["how_to"] == ""


def test_the_usage_page_shows_each_paid_helpers_pace_when_pacing_is_on():
    monitor.check(cfg(), ["claude"], reason="startup", fetch=fetch, now=NOW)
    snap = usage_hub.snapshot(cfg(use_all_paid_usage=True))
    assert snap["monitor"]["pace"]["claude"]["verdict"] == "push"


def test_check_now_asks_each_connected_provider_once():
    asked = []

    def counting(spec):
        asked.append(spec["id"])
        return fetch(spec)

    snap = usage_hub.check_now(cfg(), fetch=counting)
    assert asked == ["claude", "copilot"]
    assert snap["monitor"]["last_reason"] == "asked"


def test_check_now_does_nothing_when_the_monitor_is_off():
    asked = []
    result = usage_hub.check_now(cfg(enabled=False), fetch=lambda spec: asked.append(spec) or fetch(spec))
    assert asked == [] and result["ok"] is False


def test_check_now_is_a_click_never_a_page_load():
    from faraday_ops.control.server import READ_ROUTES, WRITE_ROUTES

    assert "/v1/workbench/usage/check" in WRITE_ROUTES
    assert "/v1/workbench/usage/check" not in READ_ROUTES

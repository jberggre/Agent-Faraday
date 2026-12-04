"""Dashboard -> Usage: every provider's allowance, with a refresh policy that never spends quota by itself."""
from __future__ import annotations

import pytest

from faraday_ops import usage_widget
from faraday_ops.workbench import usage_hub

NOW = "2026-12-04T10:00:00+00:00"


def cfg():
    return {
        "usage_widget": {"enabled": True},
        "offload": {
            "enabled": True,
            "chain": ["claude", "gemini-free"],
            "providers": [
                {"name": "claude", "mode": "batch", "family": "anthropic", "tier": "subscription",
                 "command": ["claude", "-p", "{prompt}"]},
                {"name": "gemini-free", "mode": "batch", "family": "google", "tier": "free_cloud",
                 "command": ["gem", "{prompt}"]},
                {"name": "local-gemma", "mode": "batch", "family": "local", "local_gpu": True,
                 "command": ["ollama", "{prompt}"]},
                {"name": "stopped", "mode": "batch", "family": "x", "blocked_reason": "terms forbid it",
                 "command": ["x", "{prompt}"]},
            ],
        },
    }


class Tripwire:
    """A paid check. Any call is recorded; tests that must never call it assert zero."""

    def __init__(self):
        self.calls = []

    def __call__(self, config, name):
        self.calls.append(name)
        return {"ok": True, "state": "ready", "reason": "ready"}


@pytest.fixture(autouse=True)
def widget(monkeypatch):
    usage_widget.reset()
    payload = (
        b'{"app":"CodeMode","generated_at":"%s","providers":['
        b'{"provider_id":"copilot","label":"GitHub Copilot","captured_at":"%s","from_cache":false,'
        b'"windows":[{"label":"Premium requests","percent":40.0,"resets_at":"2027-01-01T00:00:00+00:00"}]}]}'
    ) % (NOW.encode(), NOW.encode())
    monkeypatch.setattr(usage_widget, "_fetch", lambda url: payload)


def rows_by_id(snapshot):
    return {row["id"]: row for row in snapshot["rows"]}


def test_a_snapshot_never_calls_a_paid_check_however_often_it_is_asked():
    trip = Tripwire()
    for _ in range(5):
        usage_hub.snapshot(cfg(), check=trip)
    assert trip.calls == []


def test_paid_providers_show_as_never_auto_polled_with_a_refresh_button_flag():
    rows = rows_by_id(usage_hub.snapshot(cfg(), check=Tripwire()))
    for name in ("claude", "gemini-free"):
        assert rows[name]["check_cost"] == "paid"
        assert rows[name]["auto"] is False
        assert rows[name]["can_refresh"] is True
        assert rows[name]["checked_at"] == ""  # never checked: no number is invented
    assert "local-gemma" not in rows or rows["local-gemma"]["check_cost"] == "free"
    assert "stopped" not in rows


def test_free_sources_refresh_on_their_own_and_show_remaining_and_reset():
    rows = rows_by_id(usage_hub.snapshot(cfg(), check=Tripwire()))
    row = rows["codemode:copilot"]
    assert row["check_cost"] == "free" and row["auto"] is True
    assert row["remaining_percent"] == 60.0
    assert row["resets_at"].startswith("2027-01-01")
    assert "gpu" in rows and rows["gpu"]["auto"] is True


def test_a_click_runs_one_paid_check_and_the_value_is_kept_with_its_time():
    trip = Tripwire()
    result = usage_hub.refresh(cfg(), "claude", check=trip)
    assert trip.calls == ["claude"]
    assert result["ok"] is True
    assert result["row"]["checked_at"]
    assert result["row"]["state"] == "ready"
    # asking for the page again shows the kept value and does not ask the provider
    rows = rows_by_id(usage_hub.snapshot(cfg(), check=trip))
    assert trip.calls == ["claude"]
    assert rows["claude"]["checked_at"] == result["row"]["checked_at"]


def test_refresh_only_ever_checks_the_one_provider_named():
    trip = Tripwire()
    usage_hub.refresh(cfg(), "gemini-free", check=trip)
    assert trip.calls == ["gemini-free"]


def test_refresh_refuses_a_provider_that_is_unknown_blocked_or_free():
    trip = Tripwire()
    for name in ("nothing", "stopped", "gpu", ""):
        assert usage_hub.refresh(cfg(), name, check=trip)["ok"] is False
    assert trip.calls == []


def test_a_failed_paid_check_is_kept_as_a_failure_not_as_ready():
    def broken(config, name):
        raise RuntimeError("offline")

    result = usage_hub.refresh(cfg(), "claude", check=broken)
    assert result["ok"] is False
    rows = rows_by_id(usage_hub.snapshot(cfg(), check=Tripwire()))
    assert rows["claude"]["state"] == "unknown"
    assert "offline" in rows["claude"]["detail"]


def test_when_the_codemode_widget_is_not_answering_the_page_says_so_and_how_to_start_it(monkeypatch):
    def down(url):
        raise OSError("refused")

    monkeypatch.setattr(usage_widget, "_fetch", down)
    usage_widget.reset()
    snap = usage_hub.snapshot(cfg(), check=Tripwire())
    assert snap["codemode"]["ok"] is False
    assert "not answering" in snap["codemode"]["reason"]
    assert snap["codemode"]["how_to"]


def test_the_checked_value_lives_under_the_harness_home(tmp_path):
    from faraday_ops import paths

    usage_hub.refresh(cfg(), "claude", check=Tripwire())
    assert (paths.home() / "state" / "usage_checks.json").is_file()


def test_the_routes_exist_and_a_page_load_is_read_only():
    from faraday_ops.control.server import READ_ROUTES, WRITE_ROUTES

    assert "/v1/workbench/usage" in READ_ROUTES
    assert "/v1/workbench/usage" not in WRITE_ROUTES
    assert "/v1/workbench/usage/refresh" in WRITE_ROUTES  # a click, never a GET
    assert "/v1/workbench/usage/refresh" not in READ_ROUTES

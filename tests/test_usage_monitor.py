"""The built-in usage monitor: when it checks, what it keeps, and how it paces paid helpers."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from faraday_ops import usage_widget
from faraday_ops.usage_monitor import monitor
from faraday_ops.usage_monitor.codemode.model import ProviderUsage, UsageWindow

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def provider(name, family="", **extra):
    spec = {"name": name, "mode": "batch", "command": [name, "{prompt}"], "family": family}
    spec.update(extra)
    return spec


def cfg(**monitor_settings):
    return {
        "offload": {
            "enabled": True,
            "providers": [
                provider("claude", "anthropic"),
                provider("antigravity", "google"),
                provider("antigravity-opus", "google"),
                provider("copilot", "github"),
                provider("freebuff", "freebuff"),
                provider("qwen", "openrouter"),
                provider("gemini", "google", blocked_reason="discontinued"),
            ],
        },
        "usage_monitor": dict(monitor_settings),
    }


def running(name, minutes):
    return {"provider": name, "started": (NOW - timedelta(minutes=minutes)).timestamp()}


def reading(windows, minutes_ago=0, error=""):
    return {
        "label": "x", "plan": "", "error": error, "hint": "",
        "captured_at": (NOW - timedelta(minutes=minutes_ago)).isoformat(),
        "windows": windows,
    }


def window(label, used, minutes_to_reset):
    return {"label": label, "percent": used, "resets_at": (NOW + timedelta(minutes=minutes_to_reset)).isoformat()}


def checked(minutes_ago, readings=None):
    return {"last_check": (NOW - timedelta(minutes=minutes_ago)).isoformat(), "readings": readings or {}}


# Settings


def test_settings_start_with_the_monitor_on_and_the_timer_off():
    found = monitor.settings({})
    assert found["enabled"] is True
    assert found["ping_on_startup"] is True
    assert found["auto_ping"] is False
    assert found["check_when_stalled_or_low"] is True
    assert found["min_minutes_between_checks"] == 60
    assert found["use_all_paid_usage"] is False


def test_settings_refuse_nonsense_and_keep_the_default():
    found = monitor.settings({"usage_monitor": {"min_minutes_between_checks": "soon", "low_at_percent": 400}})
    assert found["min_minutes_between_checks"] == 60
    assert found["low_at_percent"] == 80


# Which reading belongs to which helper


def test_helpers_map_to_the_codemode_reading_and_bucket_they_spend():
    assert monitor.match({}, "claude") == ("claude", "")
    assert monitor.match({}, "antigravity-opus") == ("antigravity", "Claude/GPT")
    assert monitor.match({}, "antigravity-hydrogen") == ("antigravity", "Gemini")
    assert monitor.match({}, "copilot-review") == ("copilot", "")
    assert monitor.match({}, "qwen") is None


def test_the_owner_can_map_a_helper_by_hand():
    settings = {"usage_monitor": {"match": {"qwen": "cursor", "claude": "antigravity:Claude/GPT"}}}
    assert monitor.match(settings, "qwen") == ("cursor", "")
    assert monitor.match(settings, "claude") == ("antigravity", "Claude/GPT")


def test_only_readings_behind_a_connected_helper_are_checked():
    assert monitor.sources(cfg()) == {
        "claude": ["claude"],
        "antigravity": ["antigravity", "antigravity-opus"],
        "copilot": ["copilot"],
        "freebuff": ["freebuff"],
    }


# When it checks


def test_it_checks_every_connected_provider_once_at_startup():
    ids, why = monitor.due(cfg(), {}, now=NOW, startup=True, active=[], last_runs={}, health={})
    assert ids == ["antigravity", "claude", "copilot", "freebuff"]
    assert why == "startup"


def test_startup_check_can_be_turned_off():
    ids, _ = monitor.due(cfg(ping_on_startup=False), {}, now=NOW, startup=True, active=[], last_runs={}, health={})
    assert ids == []


def test_nothing_is_checked_while_faraday_is_idle():
    ids, _ = monitor.due(cfg(), checked(500), now=NOW, startup=False, active=[], last_runs={}, health={})
    assert ids == []


def test_a_helper_that_has_run_long_is_checked_as_stalling():
    ids, why = monitor.due(
        cfg(), checked(90), now=NOW, startup=False, active=[running("claude", 40)], last_runs={}, health={}
    )
    assert ids == ["claude"]
    assert "stall" in why


def test_checks_wait_an_hour_after_the_last_one():
    ids, _ = monitor.due(
        cfg(), checked(20), now=NOW, startup=False, active=[running("claude", 40)], last_runs={}, health={}
    )
    assert ids == []


def test_the_hour_can_be_changed_in_settings():
    ids, _ = monitor.due(
        cfg(min_minutes_between_checks=15), checked(20), now=NOW, startup=False,
        active=[running("claude", 40)], last_runs={}, health={},
    )
    assert ids == ["claude"]


def test_a_helper_that_reads_low_is_checked():
    state = checked(90, {"claude": reading([window("Session · 5h", 85, 100)], minutes_ago=90)})
    ids, why = monitor.due(cfg(), state, now=NOW, startup=False, active=[running("claude", 2)], last_runs={}, health={})
    assert ids == ["claude"]
    assert "low" in why


def test_a_healthy_helper_with_room_is_left_alone():
    state = checked(90, {"claude": reading([window("Session · 5h", 30, 100)], minutes_ago=90)})
    ids, _ = monitor.due(cfg(), state, now=NOW, startup=False, active=[running("claude", 2)], last_runs={}, health={})
    assert ids == []


def test_only_the_providers_in_use_are_checked():
    ids, _ = monitor.due(
        cfg(), checked(90), now=NOW, startup=False,
        active=[running("claude", 40), running("qwen", 40)], last_runs={}, health={},
    )
    assert ids == ["claude"]


def test_a_helper_resting_after_a_rate_limit_counts_as_stalling_while_faraday_works():
    ids, why = monitor.due(
        cfg(), checked(90), now=NOW, startup=False, active=[running("qwen", 1)],
        last_runs={"copilot": NOW - timedelta(minutes=10)}, health={"copilot": {"cooldown_s": 300}},
    )
    assert ids == ["copilot"]
    assert "stall" in why


def test_a_helper_that_last_ran_hours_ago_is_not_in_use():
    ids, _ = monitor.due(
        cfg(), checked(90), now=NOW, startup=False, active=[running("qwen", 1)],
        last_runs={"copilot": NOW - timedelta(hours=3)}, health={"copilot": {"cooldown_s": 300}},
    )
    assert ids == []


def test_stall_and_low_checks_can_be_turned_off():
    ids, _ = monitor.due(
        cfg(check_when_stalled_or_low=False), checked(90), now=NOW, startup=False,
        active=[running("claude", 40)], last_runs={}, health={},
    )
    assert ids == []


def test_the_timer_checks_everything_when_the_owner_turns_it_on():
    settings = cfg(auto_ping=True, auto_ping_every_min=15)
    ids, why = monitor.due(settings, checked(16), now=NOW, startup=False, active=[], last_runs={}, health={})
    assert ids == ["antigravity", "claude", "copilot", "freebuff"]
    assert why == "timer"
    ids, _ = monitor.due(settings, checked(5), now=NOW, startup=False, active=[], last_runs={}, health={})
    assert ids == []


def test_a_monitor_turned_off_never_checks():
    ids, _ = monitor.due(cfg(enabled=False), {}, now=NOW, startup=True, active=[], last_runs={}, health={})
    assert ids == []


# Checking and keeping readings


def test_a_check_keeps_each_reading_and_passes_no_secret_to_the_reader():
    asked = []

    def fetch(spec):
        asked.append(spec)
        return ProviderUsage(
            provider_id=spec["id"], label=spec["label"], plan="Max",
            windows=[UsageWindow("Session · 5h", percent=42.0, resets_at=NOW + timedelta(hours=2))],
        )

    state = monitor.check(cfg(), ["claude"], reason="startup", fetch=fetch, now=NOW)
    assert asked == [{"type": "claude", "id": "claude", "label": "Claude"}]
    kept = monitor.load_state()
    assert kept == state
    assert kept["last_check"] == NOW.isoformat()
    assert kept["last_reason"] == "startup"
    assert kept["readings"]["claude"]["windows"][0]["percent"] == 42.0
    assert kept["readings"]["claude"]["plan"] == "Max"


def test_a_failed_reading_keeps_the_last_good_numbers_and_shows_the_problem():
    good = lambda spec: ProviderUsage(spec["id"], spec["label"], windows=[UsageWindow("Week", percent=10.0)])  # noqa: E731
    bad = lambda spec: ProviderUsage(spec["id"], spec["label"], error="Rate limited (HTTP 429)")  # noqa: E731
    monitor.check(cfg(), ["claude"], reason="startup", fetch=good, now=NOW - timedelta(hours=2))
    monitor.check(cfg(), ["claude"], reason="stall", fetch=bad, now=NOW)
    kept = monitor.load_state()["readings"]["claude"]
    assert kept["windows"][0]["percent"] == 10.0
    assert kept["error"] == "Rate limited (HTTP 429)"
    assert kept["captured_at"] == (NOW - timedelta(hours=2)).isoformat()


def test_the_usage_page_reads_the_built_in_monitor():
    fetch = lambda spec: ProviderUsage(  # noqa: E731
        spec["id"], spec["label"], windows=[UsageWindow("Session · 5h", percent=60.0, resets_at=NOW + timedelta(hours=1))]
    )
    monitor.check(cfg(), ["claude"], reason="startup", fetch=fetch, now=NOW)
    usage_widget.reset()
    answer = usage_widget.read(cfg())
    assert answer["ok"] is True
    assert answer["source"] == "built-in"
    (row,) = answer["rows"]
    assert row["id"] == "claude"
    assert row["used_percent"] == 60.0
    assert row["window"] == "Session · 5h"


def test_without_a_reading_the_usage_page_says_so():
    usage_widget.reset()
    answer = usage_widget.read(cfg())
    assert answer["ok"] is False
    assert answer["reason"] == "not checked yet"


# Pacing


def test_pacing_is_off_until_the_owner_turns_it_on():
    state = {"readings": {"claude": reading([window("Session · 5h", 20, 30)])}}
    assert monitor.pace(cfg(), ["claude"], now=NOW, state=state) == {}


def test_pacing_pushes_a_paid_helper_whose_5_hour_window_is_about_to_reset():
    state = {"readings": {"claude": reading([window("Session · 5h", 20, 30)])}}
    paced = monitor.pace(cfg(use_all_paid_usage=True), ["claude", "qwen"], now=NOW, state=state)
    assert paced["claude"].verdict == "push"
    assert "qwen" not in paced


def test_pacing_leaves_free_helpers_alone():
    state = {"readings": {"freebuff": reading([window("Session · 5h", 20, 30)])}}
    assert monitor.pace(cfg(use_all_paid_usage=True), ["freebuff"], now=NOW, state=state) == {}


def test_pacing_reads_only_the_bucket_a_helper_spends():
    state = {"readings": {"antigravity": reading([
        window("Gemini · 5h", 20, 30),
        window("Claude/GPT · 5h", 98, 30),
    ])}}
    paced = monitor.pace(cfg(use_all_paid_usage=True), ["antigravity", "antigravity-opus"], now=NOW, state=state)
    assert paced["antigravity"].verdict == "push"
    assert paced["antigravity-opus"].verdict == "keep"


def test_pacing_ignores_a_reading_that_is_too_old_to_trust():
    state = {"readings": {"claude": reading([window("Session · 5h", 20, 30)], minutes_ago=6 * 60)}}
    paced = monitor.pace(cfg(use_all_paid_usage=True), ["claude"], now=NOW, state=state)
    assert paced["claude"].verdict == "keep"


# The background loop


def test_the_loop_checks_once_at_startup_then_waits():
    calls = []
    loop = monitor.Monitor(cfg(), fetch=lambda spec: calls.append(spec["id"]) or ProviderUsage(spec["id"], spec["label"]),
                           active=lambda: [], last_runs=lambda: {}, health=lambda: {})
    loop.tick(NOW)
    loop.tick(NOW + timedelta(minutes=1))
    assert sorted(calls) == ["antigravity", "claude", "copilot", "freebuff"]


def test_the_loop_never_dies_on_a_broken_reader():
    def broken(_spec):
        raise RuntimeError("boom")

    loop = monitor.Monitor(cfg(), fetch=broken, active=lambda: [], last_runs=lambda: {}, health=lambda: {})
    loop.tick(NOW)
    assert "boom" in loop.errors[-1]


def test_with_pacing_on_a_paid_helper_in_use_with_an_old_reading_is_checked_at_most_hourly():
    state = checked(90, {"claude": reading([window("Session · 5h", 30, 100)], minutes_ago=180)})
    on = cfg(use_all_paid_usage=True)
    ids, why = monitor.due(on, state, now=NOW, startup=False, active=[running("claude", 2)], last_runs={}, health={})
    assert ids == ["claude"] and why == "pacing"
    assert monitor.due(cfg(), state, now=NOW, startup=False, active=[running("claude", 2)], last_runs={}, health={})[0] == []
    recent = checked(30, state["readings"])
    assert monitor.due(on, recent, now=NOW, startup=False, active=[running("claude", 2)], last_runs={}, health={})[0] == []

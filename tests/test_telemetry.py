"""A pulse only while a sprint is live; otherwise one digest, then silence."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from faraday_ops import budget, config, telemetry

MOMENT = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)


def cfg(*, routine: bool = True):
    loaded = config.load()
    loaded["daemon"]["telegram"]["routine_reports"] = routine
    loaded["daemon"]["gpu_minutes_per_day"] = 90  # the owner raises their own cap; tests pin theirs
    # Pin the timezone so cadence/digest logic is deterministic regardless of
    # whether the shipped config has system.timezone (the public export drops it).
    loaded.setdefault("system", {})["timezone"] = "Etc/GMT+7"
    return loaded


def live_run(**overrides):
    payload = {
        "status": "working",
        "sprint_id": "20261122-0900",
        "task_title": "ribbed planter",
        "why_chosen": "serves goal company-margin",
        "step": "iteration 3/5",
        "branch": "faraday/auto-20261122-0900",
        "heartbeat_at": MOMENT.isoformat(),
    }
    payload.update(overrides)
    return payload


def test_a_live_sprint_gets_a_pulse():
    assert telemetry.cadence(cfg(), now=MOMENT, run=live_run()) == "pulse"


def test_a_stale_working_run_is_not_live_and_not_pulsed():
    stale = live_run(heartbeat_at=(MOMENT - timedelta(hours=2)).isoformat())
    assert telemetry.run_is_live(stale, now=MOMENT) is False
    assert telemetry.cadence(cfg(), now=MOMENT, run=stale) is None


def test_a_recent_pulse_is_not_repeated():
    recent = (MOMENT - timedelta(minutes=5)).isoformat()
    assert telemetry.cadence(cfg(), now=MOMENT, run=live_run(), last_pulse_at=recent) is None


def test_the_pulse_carries_numbers_not_adjectives():
    text = telemetry.format_pulse(
        live_run(),
        {"day": "2026-11-22", "minutes": 38.0, "measured": True},
        cap=90,
        temp_c=61,
    )
    assert "38/90 GPU min today" in text
    assert "61C" in text
    assert "Task: ribbed planter" in text
    assert "faraday/auto-20261122-0900" in text


def test_the_budget_is_reported_in_local_days():
    # 09:00 UTC is 02:00 at UTC-7: still the same calendar day there.
    assert budget.local_day(cfg(), MOMENT) == "2026-11-22"


def test_an_idle_machine_sends_a_digest_not_a_pulse(monkeypatch):
    monkeypatch.setattr(budget, "after_hour", lambda moment, hour: True)
    assert telemetry.cadence(cfg(), now=MOMENT, run={"status": "idle"}) == "digest"


def test_before_the_digest_hour_an_idle_machine_is_silent(monkeypatch):
    monkeypatch.setattr(budget, "after_hour", lambda moment, hour: False)
    assert telemetry.cadence(cfg(), now=MOMENT, run={"status": "idle"}) is None


def test_the_digest_says_the_goal_mode_and_the_counts():
    text = telemetry.format_digest(
        cfg(),
        now=MOMENT,
        budget_state={"day": "2026-11-22", "minutes": 12.0, "measured": True},
        goals_status={
            "scorable": 0,
            "mode": "hygiene-only",
            "warnings": [{"line": 0, "message": "no `##` goals found"}],
            "goals": [],
        },
        overnight={"ticks": 4, "executed": 2, "owner_items": 1, "errors": 0},
        run={"status": "idle"},
    )
    assert "mode hygiene-only" in text
    assert "4 tick(s)" in text
    assert "12/90" in text
    assert "Sprints: idle" in text


def test_an_unmeasured_budget_is_labelled():
    text = telemetry.format_digest(
        cfg(),
        now=MOMENT,
        budget_state={"day": "2026-11-22", "minutes": 0.0, "measured": False},
        goals_status={"scorable": 0, "mode": "goals", "warnings": [], "goals": []},
        overnight={"ticks": 0, "executed": 0, "owner_items": 0, "errors": 0},
        run={"status": "idle"},
    )
    assert "unmeasured" in text


def test_build_returns_nothing_when_nothing_is_due(monkeypatch):
    monkeypatch.setattr(budget, "after_hour", lambda moment, hour: False)
    payload = telemetry.build(cfg(), now=MOMENT, run={"status": "idle"})
    assert payload["kind"] == "none"
    assert payload["text"] == ""


def test_routine_pulses_are_off_by_default_but_the_digest_stays(monkeypatch):
    monkeypatch.setattr(budget, "after_hour", lambda moment, hour: True)
    assert telemetry.cadence(cfg(routine=False), now=MOMENT, run=live_run()) is None
    assert telemetry.cadence(cfg(routine=False), now=MOMENT, run={"status": "idle"}) == "digest"

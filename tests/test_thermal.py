"""Thermal thresholds: one alert per crossing, and a clear when it cools.

The watchdog's whole value is that it does not repeat itself, so the latch is the
behaviour under test.
"""
from __future__ import annotations

from faraday_ops import sensors, thermal


def reading(name: str, value: float | None, unit: str = "C") -> sensors.Reading:
    return sensors.Reading(name, value, unit, "test", "" if value is not None else "unavailable")


LIMITS = thermal.Limits(alert_c=78.0, resume_c=70.0, lock_alert_ms=2000.0, disk_alert_pct=80.0)


def test_resume_must_be_below_alert():
    try:
        thermal.Limits(alert_c=70.0, abort_c=70.0, resume_c=82.0)
    except ValueError as exc:
        assert "never clears" in str(exc)
    else:  # pragma: no cover - the default must fail loudly
        raise AssertionError("an impossible threshold pair was accepted")


def test_crossing_alerts_once_then_latches():
    events, state = thermal.evaluate([reading("gpu_temp_c", 84.0)], LIMITS, {})
    assert [event["kind"] for event in events] == ["thermal_alert"]
    assert events[0]["value"] == 84.0
    assert events[0]["limit"] == 78.0
    assert events[0]["persona"] == "nebula"

    again, state = thermal.evaluate([reading("gpu_temp_c", 86.0)], LIMITS, state)
    assert again == []
    assert state["above"]["gpu_temp_c"] is True


def test_cooling_emits_a_clear_and_rearms():
    _, state = thermal.evaluate([reading("cpu_temp_c", 83.0)], LIMITS, {})
    events, state = thermal.evaluate([reading("cpu_temp_c", 69.0)], LIMITS, state)
    assert [event["kind"] for event in events] == ["thermal_clear"]

    events, _ = thermal.evaluate([reading("cpu_temp_c", 83.0)], LIMITS, state)
    assert [event["kind"] for event in events] == ["thermal_alert"]


def test_band_between_thresholds_does_not_flap():
    _, state = thermal.evaluate([reading("gpu_temp_c", 83.0)], LIMITS, {})
    for value in (82.0, 80.0, 71.0, 72.0):
        events, state = thermal.evaluate([reading("gpu_temp_c", value)], LIMITS, state)
        assert events == []


def test_unmeasured_readings_are_ignored():
    events, state = thermal.evaluate([reading("gpu_temp_c", None)], LIMITS, {})
    assert events == []
    assert "gpu_temp_c" not in (state.get("above") or {})


def test_lock_wait_raises_a_storage_alert():
    events, _ = thermal.evaluate(
        [reading("sqlite_lock_wait_ms", 2400.0, "ms")], LIMITS, {}
    )
    assert [event["kind"] for event in events] == ["storage_alert"]
    assert events[0]["limit"] == 2000.0


def test_disk_alert_has_its_own_hysteresis():
    _, state = thermal.evaluate([reading("disk_used_pct", 90.0, "%")], LIMITS, {})
    assert state["above"]["disk_used_pct"] is True
    events, state = thermal.evaluate([reading("disk_used_pct", 74.0, "%")], LIMITS, state)
    assert [event["kind"] for event in events] == ["storage_clear"]


def test_message_carries_the_number_and_the_limit():
    message = thermal.format_event(
        {"kind": "thermal_alert", "check": "gpu_temp_c", "value": 84.0, "unit": "C", "limit": 78.0}
    )
    assert "84.0C" in message
    assert "78.0C" in message
    assert "Nebula only" in message


def test_thresholds_come_from_config():
    cfg = {
        "thermal": {
            "throttle_at_c": 80,
            "alert_at_c": 80,
            "resume_at_c": 65,
            "lock_wait_alert_ms": 500,
            "disk_alert_pct": 90,
        }
    }
    limits = thermal.limits_from_config(cfg)
    assert limits == thermal.Limits(
        alert_c=80.0,
        abort_c=80.0,
        resume_c=65.0,
        lock_alert_ms=500.0,
        disk_alert_pct=90.0,
    )


def test_shipped_config_matches_soul_pillar_three():
    from faraday_ops import config as config_mod

    limits = thermal.limits_from_config(config_mod.load())
    assert limits.alert_c == 78.0
    assert limits.abort_c == 78.0
    assert limits.lock_alert_ms == 2000.0
    assert limits.resume_c < limits.alert_c


def test_mismatched_alert_and_abort_are_refused():
    # the notification and the pause are one crossing. Accepting 82/78
    # here would quietly alert four degrees late.
    try:
        thermal.Limits(alert_c=82.0, abort_c=78.0, resume_c=70.0)
    except ValueError as exc:
        assert "same crossing" in str(exc)
    else:  # pragma: no cover - the invariant must fail loudly
        raise AssertionError("a mismatched alert/abort pair was accepted")


def test_the_abort_ceiling_comes_from_the_unit_environment(monkeypatch):
    cfg = {"thermal": {"throttle_at_c": 80, "resume_at_c": 70}}
    monkeypatch.setenv("FARADAY_THERMAL_ABORT_C", "78")
    assert thermal.limits_from_config(cfg).abort_c == 78.0


def test_the_watchdog_pauses_autonomous_work_at_the_abort_ceiling(tmp_path, caplog):
    from daemons import thermal_watchdog

    cfg = {"storage": {"sqlite_path": str(tmp_path / "knowledge.db")}}
    limits = thermal.Limits(alert_c=78.0, abort_c=78.0, resume_c=70.0)
    actions: list[float] = []

    def abort(cfg, reading):
        actions.append(reading.value)
        return {"ok": True, "until": "2026-11-23T17:00:00+00:00"}

    with caplog.at_level("WARNING"):
        events = thermal_watchdog.tick(
            cfg,
            notifier=None,
            limits=limits,
            readings_fn=lambda _cfg: [reading("gpu_temp_c", 79.0)],
            abort_fn=abort,
        )
    assert [event["kind"] for event in events] == ["thermal_alert"]
    assert events[0]["limit"] == 78.0
    assert actions == [79.0]
    assert "ABORT: gpu_temp_c at 79C >= 78C" in caplog.text
    state = thermal_watchdog.load_state(thermal_watchdog._state_path(cfg))
    assert state["aborted"] is True

    thermal_watchdog.tick(
        cfg,
        notifier=None,
        limits=limits,
        readings_fn=lambda _cfg: [reading("gpu_temp_c", 80.0)],
        abort_fn=abort,
    )
    # Still hot: the pause is renewed, so it cannot lapse while the card is hot.
    assert actions == [79.0, 80.0]

    thermal_watchdog.tick(
        cfg,
        notifier=None,
        limits=limits,
        readings_fn=lambda _cfg: [reading("gpu_temp_c", 69.0)],
        abort_fn=abort,
    )
    state = thermal_watchdog.load_state(thermal_watchdog._state_path(cfg))
    assert state["aborted"] is False


def test_a_dry_run_abort_does_not_latch(tmp_path, caplog):
    from daemons import thermal_watchdog

    cfg = {"storage": {"sqlite_path": str(tmp_path / "knowledge.db")}}
    limits = thermal.Limits(alert_c=78.0, abort_c=78.0, resume_c=70.0)
    with caplog.at_level("WARNING"):
        thermal_watchdog.tick(
            cfg,
            notifier=None,
            limits=limits,
            readings_fn=lambda _cfg: [reading("gpu_temp_c", 79.0)],
            abort_fn=None,
        )
    state = thermal_watchdog.load_state(thermal_watchdog._state_path(cfg))
    assert state.get("aborted") is not True
    assert "no action (dry run)" in caplog.text


def test_the_pause_is_renewed_until_the_card_cools_below_resume(tmp_path):
    """Review A11: two hot ticks 31 minutes apart both pause; the band keeps it."""
    from daemons import thermal_watchdog

    cfg = {"storage": {"sqlite_path": str(tmp_path / "knowledge.db")}}
    limits = thermal.Limits(alert_c=78.0, abort_c=78.0, resume_c=70.0)
    actions: list[float] = []

    def abort(cfg, reading):
        actions.append(reading.value)
        return {"ok": True, "until": "later"}

    def run(value: float) -> dict:
        thermal_watchdog.tick(
            cfg,
            notifier=None,
            limits=limits,
            readings_fn=lambda _cfg: [reading("gpu_temp_c", value)],
            abort_fn=abort,
        )
        return thermal_watchdog.load_state(thermal_watchdog._state_path(cfg))

    run(79.0)
    run(79.0)  # 31 minutes later, the first 30-minute pause has lapsed
    assert actions == [79.0, 79.0]
    state = run(74.0)  # below the ceiling, not yet below resume
    assert state["aborted"] is True
    assert actions == [79.0, 79.0, 74.0]
    state = run(69.0)
    assert state["aborted"] is False
    assert actions == [79.0, 79.0, 74.0]


def test_the_config_does_not_claim_the_watchdog_kills_gpu_jobs():
    from pathlib import Path

    text = (Path(__file__).resolve().parent.parent / "config" / "config.yaml").read_text()
    line = next(line for line in text.splitlines() if "throttle_at_c:" in line)
    assert "kill" not in line

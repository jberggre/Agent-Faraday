"""The CPU gets its own pause threshold, and a pause is never allowed to lapse while the card is unmeasured.

An independent review (2026-11-28) found the watchdog alerted on CPU temperature but only ever paused
on the GPU, and that a pause latched on a GPU reading stopped being renewed when that reading dropped out."""
from __future__ import annotations

from daemons import thermal_watchdog
from faraday_ops import sensors, thermal
from test_thermal import reading


def _cfg(tmp_path) -> dict:
    return {"storage": {"sqlite_path": str(tmp_path / "knowledge.db")}}


def _tick(cfg, limits, *readings, actions):
    def abort(_cfg, r):
        actions.append((r.name, r.value))
        return {"ok": True, "until": "2026-11-28T20:00:00+00:00"}

    return thermal_watchdog.tick(cfg, notifier=None, limits=limits, readings_fn=lambda _c: list(readings), abort_fn=abort)


def _state(cfg) -> dict:
    return thermal_watchdog.load_state(thermal_watchdog._state_path(cfg))


LIMITS = thermal.Limits(alert_c=90.0, abort_c=90.0, resume_c=80.0, cpu_pause_c=95.0)


def test_the_default_cpu_pause_threshold_is_95_and_configurable_and_can_be_off() -> None:
    assert thermal.limits_from_config({}).cpu_pause_c == 95.0
    assert thermal.limits_from_config({"thermal": {"cpu_pause_at_c": 92}}).cpu_pause_c == 92.0
    assert thermal.limits_from_config({"thermal": {"cpu_pause_at_c": None}}).cpu_pause_c is None


def test_a_cpu_at_the_pause_threshold_pauses_autonomous_work(tmp_path) -> None:
    cfg, actions = _cfg(tmp_path), []
    _tick(cfg, LIMITS, reading("gpu_temp_c", 60.0), reading("cpu_temp_c", 96.0), actions=actions)
    assert actions == [("cpu_temp_c", 96.0)]
    assert _state(cfg)["aborted"] is True


def test_an_ordinary_cpu_burst_below_the_threshold_does_not_pause(tmp_path) -> None:
    cfg, actions = _cfg(tmp_path), []
    _tick(cfg, LIMITS, reading("gpu_temp_c", 60.0), reading("cpu_temp_c", 91.0), actions=actions)
    assert actions == []


def test_with_the_cpu_threshold_off_a_hot_cpu_does_not_pause(tmp_path) -> None:
    cfg, actions = _cfg(tmp_path), []
    off = thermal.Limits(alert_c=90.0, abort_c=90.0, resume_c=80.0, cpu_pause_c=None)
    _tick(cfg, off, reading("gpu_temp_c", 60.0), reading("cpu_temp_c", 99.0), actions=actions)
    assert actions == []


def test_a_cpu_pause_is_renewed_while_hot_and_clears_when_it_cools(tmp_path) -> None:
    cfg, actions = _cfg(tmp_path), []
    _tick(cfg, LIMITS, reading("gpu_temp_c", 60.0), reading("cpu_temp_c", 96.0), actions=actions)
    _tick(cfg, LIMITS, reading("gpu_temp_c", 60.0), reading("cpu_temp_c", 88.0), actions=actions)
    assert len(actions) == 2, "still within 10 C of the threshold: the pause is renewed"
    _tick(cfg, LIMITS, reading("gpu_temp_c", 60.0), reading("cpu_temp_c", 80.0), actions=actions)
    assert _state(cfg)["aborted"] is False


def test_a_gpu_pause_is_renewed_when_the_gpu_reading_drops_out(tmp_path) -> None:
    cfg, actions = _cfg(tmp_path), []
    _tick(cfg, LIMITS, reading("gpu_temp_c", 91.0), actions=actions)
    blind = sensors.Reading("gpu_temp_c", None, detail="nvidia-smi did not answer")
    _tick(cfg, LIMITS, blind, actions=actions)
    assert len(actions) == 2, "a pause must not lapse while the card cannot be read"
    assert _state(cfg)["aborted"] is True

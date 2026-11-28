"""Thermal and storage thresholds as a pure decision step.

The watchdog polls, the cluster sentinel polls, and the HUD displays; all three
must agree on when "too hot" starts and when it has cleared. That agreement lives
here as a function with no I/O, so it can be tested with fabricated readings.

Thresholds come from `config/config.yaml` `thermal:` — which is also where
SOUL.md's 78 C / 2000 ms are recorded. Hysteresis is not decoration:
without `resume_at_c` a 79 C afternoon produces one alert per poll.

The approved harness plan makes 78 C the abort ceiling. The alert and abort are
the same crossing: one notification and one pause, not two competing limits.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from . import config as config_mod
from . import sensors

PERSONA = "nebula"
DEFAULT_ALERT_C = 78.0
DEFAULT_ABORT_C = 78.0
DEFAULT_RESUME_C = 70.0
DEFAULT_CPU_PAUSE_C = 95.0  # close to a desktop CPU's own limit, well above ordinary load
DEFAULT_LOCK_ALERT_MS = 2000.0
DEFAULT_DISK_ALERT_PCT = 80.0


@dataclass(frozen=True)
class Limits:
    """The thresholds that fire, and the ones that clear."""

    alert_c: float = DEFAULT_ALERT_C
    abort_c: float = DEFAULT_ABORT_C
    resume_c: float = DEFAULT_RESUME_C
    lock_alert_ms: float = DEFAULT_LOCK_ALERT_MS
    disk_alert_pct: float = DEFAULT_DISK_ALERT_PCT
    # The close-watch tier: from here up, below the ceiling, the card is busy but not
    # backed off, so it is sampled faster and logged each tick. None switches it off.
    watch_c: float | None = None
    # A CPU often runs near the GPU's ceiling under ordinary load, so it has its own pause
    # threshold. None turns the CPU pause off; the alert at `abort_c` is unchanged.
    cpu_pause_c: float | None = DEFAULT_CPU_PAUSE_C

    def __post_init__(self) -> None:
        if self.watch_c is not None and not (self.resume_c <= self.watch_c < self.alert_c):
            raise ValueError(
                f"thermal.watch_at_c ({self.watch_c}) must be at or above thermal.resume_at_c "
                f"({self.resume_c}) and below thermal.alert_at_c ({self.alert_c})"
            )
        if self.resume_c >= self.alert_c:
            raise ValueError(
                f"thermal.resume_at_c ({self.resume_c}) must be below "
                f"thermal.alert_at_c ({self.alert_c}), otherwise the alert never clears"
            )
        if self.abort_c <= self.resume_c:
            raise ValueError(
                f"thermal abort ({self.abort_c}) must be above "
                f"thermal.resume_at_c ({self.resume_c}), otherwise the abort never clears"
            )
        if self.alert_c != self.abort_c:
            raise ValueError(
                f"thermal.alert_at_c ({self.alert_c}) and the abort ceiling "
                f"({self.abort_c}) must be the same crossing"
            )


def limits_from_config(cfg: dict[str, Any]) -> Limits:
    thermal = config_mod.get(cfg, "thermal", default={}) or {}
    # The unit sets FARADAY_THERMAL_ABORT_C so the service's ceiling is visible
    # in systemd, not hidden in a YAML key whose name says "throttle".
    abort_c = float(
        os.environ.get("FARADAY_THERMAL_ABORT_C")
        or thermal.get("throttle_at_c", DEFAULT_ABORT_C)
    )
    return Limits(
        alert_c=float(thermal.get("alert_at_c", DEFAULT_ALERT_C)),
        abort_c=abort_c,
        resume_c=float(thermal.get("resume_at_c", DEFAULT_RESUME_C)),
        lock_alert_ms=float(thermal.get("lock_wait_alert_ms", DEFAULT_LOCK_ALERT_MS)),
        disk_alert_pct=float(thermal.get("disk_alert_pct", DEFAULT_DISK_ALERT_PCT)),
        watch_c=float(thermal["watch_at_c"]) if thermal.get("watch_at_c") is not None else None,
        cpu_pause_c=(
            (float(thermal["cpu_pause_at_c"]) if thermal["cpu_pause_at_c"] is not None else None)
            if "cpu_pause_at_c" in thermal
            else DEFAULT_CPU_PAUSE_C
        ),
    )


_TEMPERATURES = ("cpu_temp_c", "gpu_temp_c")


def watching(readings: list[sensors.Reading], limits: Limits) -> bool:
    """True when a measured temperature is at or above the watch point (an unmeasured one is not cool or hot)."""
    if limits.watch_c is None:
        return False
    return any(
        r.name in _TEMPERATURES and r.measured and r.value is not None and r.value >= limits.watch_c
        for r in readings
    )


def next_interval(readings: list[sensors.Reading], limits: Limits, *, base_s: float, fast_s: float) -> float:
    """Seconds until the next poll: faster while watching, never slower than the base interval."""
    return min(base_s, fast_s) if watching(readings, limits) else base_s


def rules(limits: Limits) -> dict[str, tuple[float, float, str]]:
    """reading name -> (fire at, clear at, event family).

    Temperature events fire at the abort ceiling. Keeping the decision and the
    pause on different fields let a config with alert 82 / abort 78 alert too
    late; both paths now use the one number that stops work.
    """
    return {
        "cpu_temp_c": (limits.abort_c, limits.resume_c, "thermal"),
        "gpu_temp_c": (limits.abort_c, limits.resume_c, "thermal"),
        "sqlite_lock_wait_ms": (limits.lock_alert_ms, 0.0, "storage"),
        "disk_used_pct": (limits.disk_alert_pct, limits.disk_alert_pct - 5.0, "storage"),
    }


def evaluate(
    readings: list[sensors.Reading],
    limits: Limits,
    state: dict[str, Any],
    *,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Readings in, crossing events and the new latch out. No I/O."""
    above = dict(state.get("above") or {})
    thresholds = rules(limits)
    events: list[dict[str, Any]] = []

    for reading in readings:
        rule = thresholds.get(reading.name)
        if rule is None or not reading.measured or reading.value is None:
            continue
        high, low, family = rule
        was_high = bool(above.get(reading.name, False))
        if reading.value >= high and not was_high:
            above[reading.name] = True
            events.append(
                {
                    "kind": f"{family}_alert",
                    "check": reading.name,
                    "value": reading.value,
                    "unit": reading.unit,
                    "limit": high,
                    "persona": PERSONA,
                }
            )
        elif reading.value <= low and was_high:
            above[reading.name] = False
            events.append(
                {
                    "kind": f"{family}_clear",
                    "check": reading.name,
                    "value": reading.value,
                    "unit": reading.unit,
                    "limit": low,
                    "persona": PERSONA,
                }
            )

    new_state = {
        **state,
        "above": above,
        "evaluated_at": (now or datetime.now(UTC)).isoformat(),
    }
    return events, new_state


def format_event(event: dict[str, Any]) -> str:
    """A message carrying the number and the threshold, not an adjective."""
    value, unit, limit = event["value"], event.get("unit") or "", event["limit"]
    if event["kind"].endswith("_clear"):
        return (
            f"Faraday — {event['check']} recovered: {value}{unit} "
            f"(clear threshold {limit}{unit})."
        )
    return (
        f"Faraday — {event['kind'].replace('_', ' ')}: {event['check']} at "
        f"{value}{unit}, limit {limit}{unit}. Nebula only; diagnostics, not a "
        f"household message."
    )

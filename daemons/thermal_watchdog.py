#!/usr/bin/env python3
"""Thermal and storage watchdog for hub-node (build spec section 6B).

    python daemons/thermal_watchdog.py --once      # one tick, for a manual check
    python daemons/thermal_watchdog.py             # poll forever (systemd)

The build spec's reference watchdog logged a warning and did nothing else, and
returned 0.0 degrees when the GPU query failed. This one:

* treats an unmeasured sensor as unmeasured, never as cool;
* alerts once per crossing, with hysteresis, so an 83 C afternoon is one message
  rather than four an hour;
* includes the measured value and the threshold in the message;
* pauses autonomous work at the plan's 78 C alert/abort ceiling, so the owner
  notification and the action are the same crossing, and renews that pause on
  every tick until the card is below `resume_at_c` (running jobs are not killed);
* persists its latch to `logs/thermal_state.json`, so a restart does not re-alert
  a condition the owner has already seen.

The decision step is `faraday_ops.thermal`; this file is polling, logging and
delivery. It does not change the GPU power limit: that is a systemd drop-in set
once (`deploy/systemd/ollama.service.d/override.conf`, a recorded decision), and a watchdog
that re-applies a limit every 15 seconds is a new failure mode, not a safety net.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from faraday_ops import config as config_mod
from faraday_ops import (
    sensors,
    thermal,
)
from faraday_ops import state as state_mod
from faraday_ops.notify import Notifier, NotifyError, TelegramNotifier

DEFAULT_INTERVAL_S = 15.0
WATCH_INTERVAL_S = 5.0  # the poll interval while a temperature is at or above the watch point
LOG_NAME = "watchdog.log"
STATE_NAME = "thermal_state.json"

logger = logging.getLogger("faraday.watchdog")


# --------------------------------------------------------------------------
# Runtime helpers
# --------------------------------------------------------------------------
def _log_path(cfg: dict[str, Any]) -> Path:
    logs = config_mod.data_dir(cfg) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    return logs / LOG_NAME


def _state_path(cfg: dict[str, Any]) -> Path:
    return config_mod.data_dir(cfg) / "logs" / STATE_NAME


def load_state(path: Path) -> dict[str, Any]:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def read_sensors(cfg: dict[str, Any]) -> list[sensors.Reading]:
    site = config_mod.get(cfg, "operator", "site", default={}) or {}
    db_path = config_mod.get(cfg, "storage", "sqlite_path")
    readings = [
        sensors.cpu_temp_c(),
        sensors.gpu_temp_c(),
        sensors.sqlite_lock_wait_ms(db_path),
    ]
    cwd = str(site.get("cwd") or "")
    if cwd:
        readings.append(sensors.disk_used_pct(cwd))
    return readings


def pause_autonomous_work(cfg: dict[str, Any], reading: sensors.Reading) -> dict[str, Any]:
    """The abort action: stop the scheduler starting more GPU work for 30 minutes."""
    from faraday_ops import daemon as daemon_mod

    return daemon_mod.pause(cfg, "30m")


def tick(
    cfg: dict[str, Any],
    *,
    notifier: Notifier | None,
    limits: thermal.Limits | None = None,
    readings_fn: Callable[[dict[str, Any]], list[sensors.Reading]] = read_sensors,
    abort_fn: Callable[[dict[str, Any], sensors.Reading], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """One poll: measure, decide, notify, abort, persist. Returns the events raised."""
    active_limits = limits or thermal.limits_from_config(cfg)
    state_path = _state_path(cfg)
    state = load_state(state_path)
    try:
        readings = readings_fn(cfg)
    except Exception as exc:  # noqa: BLE001 - a broken sensor must not stop the loop
        logger.error("sensor read failed: %s", exc)
        return []

    events, new_state = thermal.evaluate(readings, active_limits, state)
    if thermal.watching(readings, active_limits):
        # Between the watch point and the ceiling: no alert and no pause, but never silent.
        warm = ", ".join(
            f"{r.name} {r.value:.0f}C"
            for r in readings
            if r.name in ("cpu_temp_c", "gpu_temp_c") and r.measured and r.value is not None
        )
        logger.warning(
            "WATCH: %s (watch point %.0fC, ceiling %.0fC); sampling every %.0fs",
            warm,
            active_limits.watch_c,
            active_limits.abort_c,
            WATCH_INTERVAL_S,
        )
    gpu = next((r for r in readings if r.name == "gpu_temp_c" and r.measured), None)
    current = gpu.value if gpu is not None and gpu.value is not None else None
    cpu = next((r for r in readings if r.name == "cpu_temp_c" and r.measured), None)
    cpu_now = cpu.value if cpu is not None and cpu.value is not None else None
    cpu_pause = active_limits.cpu_pause_c
    cpu_margin = max(0.0, active_limits.abort_c - active_limits.resume_c)
    gpu_hot = current is not None and current >= active_limits.abort_c
    cpu_hot = cpu_pause is not None and cpu_now is not None and cpu_now >= cpu_pause
    was_aborted = bool(state.get("aborted"))
    aborted_by = str(state.get("aborted_by") or ("gpu" if was_aborted else ""))
    # Once aborted, stay aborted until what caused it has cooled, and renew the pause on every
    # tick until then: a single 30-minute pause lapses while a part that sits at its ceiling for
    # 45 minutes is still hot. A pause the GPU caused is also held while the GPU cannot be read
    # (it is not cool, just unseen); a pause the CPU caused clears on the CPU alone, so a machine
    # without an NVIDIA reading is not held forever.
    gpu_hold = was_aborted and (
        (current is not None and current >= active_limits.resume_c)
        or (current is None and aborted_by == "gpu")
    )
    cpu_hold = (
        was_aborted
        and cpu_pause is not None
        and cpu_now is not None
        and cpu_now >= cpu_pause - cpu_margin
    )
    hot = gpu_hot or cpu_hot
    still_warm = gpu_hold or cpu_hold
    if hot or still_warm:
        if gpu_hot or (gpu_hold and not cpu_hot):
            cause, trigger, level, ceiling = "gpu", gpu, current, active_limits.abort_c
        else:
            cause, trigger, level, ceiling = "cpu", cpu, cpu_now, cpu_pause
        if trigger is None:
            # The GPU cannot be read: renew on a stated absence, not a guessed temperature.
            trigger = sensors.Reading("gpu_temp_c", None, "C", detail="no reading; pause held")
        name = trigger.name
        if abort_fn is None:
            if hot:
                logger.warning(
                    "ABORT: %s at %.0fC >= %.0fC; no action (dry run)", name, level or 0.0, ceiling or 0.0
                )
        else:
            action = abort_fn(cfg, trigger)
            new_state["aborted"] = True
            new_state["aborted_by"] = "gpu" if gpu_hot else ("cpu" if cpu_hot else aborted_by or cause)
            new_state["aborted_at"] = (
                state.get("aborted_at") if was_aborted else new_state["evaluated_at"]
            )
            until = action.get("until") or action.get("reason") or "unknown"
            if hot:
                logger.log(
                    logging.WARNING if not was_aborted else logging.INFO,
                    "ABORT: %s at %.0fC >= %.0fC; paused autonomous work until %s",
                    name,
                    level or 0.0,
                    ceiling or 0.0,
                    until,
                )
            elif level is None:
                logger.warning("ABORT held: %s cannot be read; pause renewed until %s", name, until)
            else:
                logger.info(
                    "ABORT held: %s at %.0fC is not below its resume point; pause renewed until %s",
                    name,
                    level,
                    until,
                )
    elif was_aborted:
        new_state["aborted"] = False
        new_state.pop("aborted_by", None)
        logger.info(
            "ABORT cleared: gpu_temp_c at %.0fC is below %.0fC; autonomous work may resume",
            current if current is not None else 0.0,
            active_limits.resume_c,
        )
    new_state["watching"] = thermal.watching(readings, active_limits)
    for event in events:
        message = thermal.format_event(event)
        if event["kind"].endswith("_alert"):
            logger.warning(message)
        else:
            logger.info(message)
        # The HUD's only live input: a temperature crossing becomes the mood it
        # is already drawing, and a recovery puts it back. Fire-and-forget - a
        # HUD that is not running costs one failed connect, and a silent socket
        # leaves whatever was on screen alone.
        if event["kind"] == "thermal_alert":
            state_mod.publish(
                "thermal_alert", system_temp=float(event.get("value") or 0.0)
            )
        elif event["kind"] == "thermal_clear":
            state_mod.publish("idle")
        if notifier is None:
            continue
        try:
            notifier.send(message)
        except NotifyError as exc:
            logger.error("alert delivery failed: %s", exc)
    save_state(state_path, new_state)
    return events


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="thermal_watchdog",
        description="Faraday thermal and SQLite lock watchdog",
    )
    parser.add_argument("--once", action="store_true", help="one tick, then exit")
    parser.add_argument(
        "--interval", type=float, default=DEFAULT_INTERVAL_S, help="seconds between polls"
    )
    parser.add_argument("--dry-run", action="store_true", help="log alerts, never send them")
    parser.add_argument(
        "--simulate-gpu-c",
        type=float,
        default=None,
        help="test/demo only: replace the GPU reading with this value",
    )
    parser.add_argument("--config", default=None, help="path to config/config.yaml")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = config_mod.load(args.config)
        limits = thermal.limits_from_config(cfg)
    except (config_mod.ConfigError, ValueError) as exc:
        print(f"[watchdog] {exc}", file=sys.stderr)
        return 2

    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    try:
        handlers.append(logging.FileHandler(_log_path(cfg), encoding="utf-8"))
    except OSError as exc:
        print(f"[watchdog] file logging unavailable: {exc}", file=sys.stderr)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
    )

    notifier: Notifier | None = None
    if not args.dry_run:
        try:
            notifier = TelegramNotifier.from_env()
        except NotifyError as exc:
            logger.warning("no notifier configured (%s); alerts are logged only", exc)

    logger.info(
        "watchdog started: alert %.0f C, abort %.0f C, resume %.0f C, lock %.0f ms",
        limits.alert_c,
        limits.abort_c,
        limits.resume_c,
        limits.lock_alert_ms,
    )

    def readings(cfg: dict[str, Any]) -> list[sensors.Reading]:
        rows = read_sensors(cfg)
        if args.simulate_gpu_c is None:
            return rows
        return [
            sensors.Reading("gpu_temp_c", args.simulate_gpu_c, "C", "simulated", "")
            if reading.name == "gpu_temp_c"
            else reading
            for reading in rows
        ]

    def once() -> int:
        events = tick(
            cfg,
            notifier=notifier,
            limits=limits,
            readings_fn=readings,
            abort_fn=None if args.dry_run else pause_autonomous_work,
        )
        logger.info("tick: %d event(s)", len(events))
        return 0

    if args.once:
        return once()
    try:
        while True:
            once()
            watching = bool(load_state(_state_path(cfg)).get("watching"))
            time.sleep(max(1.0, min(args.interval, WATCH_INTERVAL_S) if watching else args.interval))
    except KeyboardInterrupt:
        logger.info("watchdog stopped")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

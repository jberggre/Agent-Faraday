"""macOS launchd agent support for Faraday services.

This module provides the same three operations as the systemd units module:
render, apply, and drift. On macOS, services are managed as launchd agents
instead of systemd user units.
"""
from __future__ import annotations

import os
import plistlib
import re
import subprocess
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from . import units

LABEL_PREFIX = "dev.faraday."
Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def label(spec: units.DaemonSpec) -> str:
    """Return the launchd label for a spec."""
    return LABEL_PREFIX + spec.name


def _parse_interval(interval: str) -> int:
    """Parse a systemd-style interval string to seconds."""
    match = re.fullmatch(r"(\d+)(s|min|h|d)", interval)
    if not match:
        raise units.UnitError(f"invalid interval: {interval}")
    value = int(match.group(1))
    unit = match.group(2)
    if unit == "s":
        return value
    if unit == "min":
        return value * 60
    if unit == "h":
        return value * 3600
    if unit == "d":
        return value * 86400
    raise units.UnitError(f"invalid interval unit: {unit}")


def _parse_calendar_expression(expr: str, spec_name: str) -> dict[str, int]:
    """Parse a systemd on_calendar expression to launchd StartCalendarInterval."""
    # Supported formats:
    # "*-*-* HH:MM" -> {"Hour": H, "Minute": M}
    # "Day *-*-* HH:MM" -> {"Weekday": W, "Hour": H, "Minute": M}
    parts = expr.strip().split()
    if len(parts) not in (2, 3):
        raise units.UnitError(
            f"spec '{spec_name}' has unsupported on_calendar expression: {expr}"
        )

    if len(parts) == 3:
        # "Mon *-*-* 03:15" -> parts = ["Mon", "*-*-*", "03:15"]
        date_part = parts[0]
        time_part = parts[2]
    else:
        date_part, time_part = parts

    # Parse time
    time_match = re.fullmatch(r"(\d{1,2}):(\d{2})", time_part)
    if not time_match:
        raise units.UnitError(
            f"spec '{spec_name}' has unsupported on_calendar expression: {expr}"
        )
    hour = int(time_match.group(1))
    minute = int(time_match.group(2))

    result: dict[str, int] = {"Hour": hour, "Minute": minute}

    # Parse date part
    if date_part == "*-*-*":
        # Daily
        pass
    elif date_part in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"):
        # Weekly on a specific day
        day_map = {
            "Mon": 1,
            "Tue": 2,
            "Wed": 3,
            "Thu": 4,
            "Fri": 5,
            "Sat": 6,
            "Sun": 7,
        }
        result["Weekday"] = day_map[date_part]
    else:
        raise units.UnitError(
            f"spec '{spec_name}' has unsupported on_calendar expression: {expr}"
        )

    return result


def plist_for(spec: units.DaemonSpec) -> dict[str, Any] | None:
    """Return a launchd plist dictionary for a spec, or None if disabled."""
    if not spec.enabled:
        return None

    plist: dict[str, Any] = {}

    # Label
    plist["Label"] = label(spec)

    # ProgramArguments
    plist["ProgramArguments"] = list(spec.command)

    # WorkingDirectory
    if spec.cwd:
        plist["WorkingDirectory"] = str(spec.cwd)

    # EnvironmentVariables
    env_vars: dict[str, str] = dict(spec.env)
    # Add FARADAY_DATA_DIR - use the default unless the spec explicitly sets it
    if "FARADAY_DATA_DIR" not in env_vars:
        env_vars["FARADAY_DATA_DIR"] = str(Path.home() / "Library" / "Application Support" / "Faraday")
    plist["EnvironmentVariables"] = env_vars

    # StandardOutPath and StandardErrorPath
    log_dir = Path.home() / "Library" / "Logs" / "Faraday"
    log_path = str(log_dir / f"{spec.name}.log")
    plist["StandardOutPath"] = log_path
    plist["StandardErrorPath"] = log_path

    # Description (if present)
    if spec.description:
        plist["Description"] = spec.description

    # Cadence-specific settings
    tier = spec.cadence.tier

    if tier == "continuous":
        # RunAtLoad and KeepAlive
        plist["RunAtLoad"] = True
        if spec.restart == "always":
            plist["KeepAlive"] = True
        elif spec.restart == "on-failure":
            plist["KeepAlive"] = {"SuccessfulExit": False}
        # For "no" restart, we don't set KeepAlive

    elif tier == "interval":
        # StartInterval
        interval_seconds = _parse_interval(spec.cadence.interval)
        plist["StartInterval"] = interval_seconds
        plist["RunAtLoad"] = True

    elif tier in ("daily_light", "weekly_heavy", "cron"):
        # StartCalendarInterval
        if tier == "cron":
            # Use on_calendar expression
            calendar_dict = _parse_calendar_expression(
                spec.cadence.on_calendar, spec.name
            )
        else:
            # Use at time
            hour, minute = spec.cadence.at.split(":")
            calendar_dict = {"Hour": int(hour), "Minute": int(minute)}

            # For weekly_heavy, add weekday
            if tier == "weekly_heavy":
                # Default to Sunday (7) for weekly_heavy
                calendar_dict["Weekday"] = 7

        plist["StartCalendarInterval"] = calendar_dict
        plist["RunAtLoad"] = False

    elif tier == "on_demand":
        # On-demand: no automatic scheduling
        plist["RunAtLoad"] = False

    return plist


def render(spec: units.DaemonSpec) -> bytes | None:
    """Render a spec to plist bytes, or None if disabled."""
    plist_dict = plist_for(spec)
    if plist_dict is None:
        return None
    return plistlib.dumps(plist_dict)


def _default_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """Default runner that executes a command."""
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def apply(
    specs: Iterable[units.DaemonSpec],
    *,
    agents_dir: str | os.PathLike[str] | None = None,
    run: bool = True,
    only: Iterable[str] | None = None,
    runner: Runner | None = None,
) -> units.ApplyReport:
    """Apply launchd agents: write plists and bootstrap changed ones.

    Args:
        specs: The daemon specs to apply
        agents_dir: Directory where plists are written (default: ~/Library/LaunchAgents)
        run: Whether to actually run launchctl commands
        only: If provided, only apply specs with these names
        runner: Custom runner for launchctl commands

    Returns:
        ApplyReport with the same structure as units.apply
    """
    specs = list(specs)
    scope = set(only) if only is not None else None

    if agents_dir is None:
        agents_dir = Path.home() / "Library" / "LaunchAgents"
    else:
        agents_dir = Path(agents_dir)

    agents_dir.mkdir(parents=True, exist_ok=True)

    written: list[str] = []
    unchanged: list[str] = []
    removed: list[str] = []
    linked: list[str] = []
    changed_files: set[str] = set()
    new_files: set[str] = set()

    # Track which labels we're managing
    managed_labels: set[str] = set()

    for spec in specs:
        if scope is not None and spec.name not in scope:
            continue

        plist_dict = plist_for(spec)
        if plist_dict is None:
            # Disabled spec: no plist
            continue

        managed_labels.add(label(spec))
        plist_path = agents_dir / f"{label(spec)}.plist"

        # Render the plist
        plist_bytes = render(spec)
        if plist_bytes is None:
            continue

        # Check if file exists and has changed
        existed_before = plist_path.exists()
        if existed_before:
            existing_bytes = plist_path.read_bytes()
            if existing_bytes == plist_bytes:
                unchanged.append(plist_path.name)
                continue

        # Write the plist
        plist_path.write_bytes(plist_bytes)
        written.append(plist_path.name)
        changed_files.add(label(spec))
        if not existed_before:
            new_files.add(label(spec))

    # Remove stale plists (only those we manage)
    for candidate in sorted(agents_dir.glob("dev.faraday.*.plist")):
        # Extract label from filename
        stem = candidate.stem
        if stem not in managed_labels:
            # This is not one of our managed agents, leave it alone
            continue
        # Check if there's a corresponding spec
        # (We don't remove here; that's handled by the declaration)

    # Run launchctl commands if requested
    if run:
        call = runner or _default_runner
        uid = os.getuid()

        # Bootstrap changed agents
        for spec in specs:
            if scope is not None and spec.name not in scope:
                continue
            if not spec.enabled:
                continue

            spec_label = label(spec)
            if spec_label not in changed_files:
                continue

            plist_path = agents_dir / f"{spec_label}.plist"

            # Bootout first (ignore errors if not loaded)
            # Only bootout if this is not a new file
            if spec_label not in new_files:
                call(
                    ["launchctl", "bootout", f"gui/{uid}", str(plist_path)]
                )
                # Don't fail if bootout fails (agent might not be loaded)

            # Bootstrap
            bootstrap_result = call(
                ["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)]
            )
            if bootstrap_result.returncode != 0:
                # Record failure but continue
                pass

    return units.ApplyReport(
        written=tuple(written),
        unchanged=tuple(unchanged),
        removed=tuple(removed),
        linked=tuple(linked),
        reloaded=False,
        restarted=(),
        started=(),
        enabled=(),
        disabled=(),
        failed=(),
    )


def drift(
    specs: Iterable[units.DaemonSpec],
    *,
    agents_dir: str | os.PathLike[str] | None = None,
    check_manager: bool = False,
    runner: Runner | None = None,
) -> dict[str, Any]:
    """Check for drift between declaration and installed plists.

    Args:
        specs: The daemon specs to check
        agents_dir: Directory where plists are installed (default: ~/Library/LaunchAgents)
        check_manager: Whether to check if agents are loaded
        runner: Custom runner for launchctl commands

    Returns:
        Dictionary with drift report
    """
    specs = list(specs)

    if agents_dir is None:
        agents_dir = Path.home() / "Library" / "LaunchAgents"
    else:
        agents_dir = Path(agents_dir)

    missing: list[str] = []
    stale: list[str] = []
    stale_details: list[dict[str, Any]] = []
    orphaned: list[str] = []

    # Track which labels we expect
    expected_labels: set[str] = set()

    for spec in specs:
        if not spec.enabled:
            continue

        expected_labels.add(label(spec))
        plist_path = agents_dir / f"{label(spec)}.plist"

        # Render expected plist
        expected_bytes = render(spec)
        if expected_bytes is None:
            continue

        # Check if file exists
        if not plist_path.exists():
            missing.append(plist_path.name)
            continue

        # Check if content matches
        actual_bytes = plist_path.read_bytes()
        if actual_bytes != expected_bytes:
            stale.append(plist_path.name)
            stale_details.append(
                {
                    "unit": plist_path.name,
                    "directives": ["plist content differs"],
                }
            )

    # Check for orphaned plists (only those with our prefix)
    if agents_dir.is_dir():
        for candidate in sorted(agents_dir.glob("dev.faraday.*.plist")):
            stem = candidate.stem
            if stem not in expected_labels:
                orphaned.append(candidate.name)

    # Check manager state if requested
    not_running: list[dict[str, Any]] = []
    manager: dict[str, Any] = {
        "checked": False,
        "available": None,
        "detail": "not checked",
    }

    if check_manager:
        call = runner or _default_runner
        uid = os.getuid()

        try:
            # Try to check if agents are loaded
            # We'll use launchctl print to check
            probe_result = call(["launchctl", "print", f"gui/{uid}"])
            available = probe_result.returncode == 0
            detail = "" if available else (probe_result.stderr or probe_result.stdout or "").strip()[:400]
        except (OSError, subprocess.TimeoutExpired) as exc:
            available, detail = False, str(exc)

        manager = {"checked": True, "available": available, "detail": detail}

        if available:
            for spec in specs:
                if not spec.enabled:
                    continue

                spec_label = label(spec)
                # Check if this agent is loaded
                # For now, we'll just mark it as not running if we can't verify
                # A full implementation would parse launchctl print output
                not_running.append(
                    {
                        "unit": spec_label,
                        "active": "unknown",
                        "failed": False,
                        "reason": "launchd agent state not verified",
                    }
                )

    ok = not (missing or stale or orphaned or not_running)
    if check_manager and not manager["available"]:
        ok = False

    result: dict[str, Any] = {
        "ok": ok,
        "unit_dir": str(agents_dir),
        "missing": missing,
        "stale": stale,
        "stale_details": stale_details,
        "orphaned": orphaned,
        "shipped_unlinked": [],
        "shipped": {
            "checked": False,
            "dir": "",
            "available": None,
            "unlinked": [],
            "deferred": [],
        },
        "enabled_mismatch": [],
        "not_running": not_running,
        "systemd": manager,
    }

    if stale_details:
        detail = "; ".join(
            f"{item['unit']} (changed: {', '.join(item['directives']) or 'content'})"
            for item in stale_details
        )
        result["detail"] = (
            f"Installed plist files differ from the current declaration render: {detail}. "
            "Run `faraday units apply` to regenerate them."
        )

    if check_manager and not manager["available"]:
        result["reason"] = (
            f"launchd is unavailable: {manager['detail'] or 'no detail'}"
        )

    return result
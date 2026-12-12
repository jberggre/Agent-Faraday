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

# `launchctl bootout` exits 3 ("No such process") for an agent that is not loaded (measured on macOS 12).
_BOOTOUT_NOT_LOADED = 3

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


def _parse_calendar_expression(expr: str, spec_name: str) -> dict[str, int] | list[dict[str, int]]:
    """Parse a systemd on_calendar expression to launchd StartCalendarInterval.

    Accepted forms:
      "*-*-* HH:MM[:SS]"           -> {"Hour": H, "Minute": M}
      "Mon *-*-* HH:MM[:SS]"       -> {"Weekday": W, "Hour": H, "Minute": M}
      "Mon,Wed,Fri *-*-* HH:MM"    -> [{"Weekday": W, ...}, ...]
      "Mon..Fri *-*-* HH:MM"       -> [{"Weekday": W, ...}, ...]

    Seconds must be 00.  Weekday numbers follow launchd: Sun=0, Mon=1, ..., Sat=6.
    """
    parts = expr.strip().split()
    if len(parts) not in (2, 3):
        raise units.UnitError(
            f"spec '{spec_name}' has unsupported on_calendar expression: {expr}. "
            "Accepted forms: [DAYS] *-*-* HH:MM[:SS] where DAYS is a weekday name, "
            "comma-separated list, or range (e.g. Mon, Mon,Wed, Mon..Fri)"
        )

    if len(parts) == 3:
        date_part = parts[0]
        time_part = parts[2]
    else:
        date_part, time_part = parts

    # Parse time: HH:MM or HH:MM:SS
    time_match = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", time_part)
    if not time_match:
        raise units.UnitError(
            f"spec '{spec_name}' has unsupported on_calendar expression: {expr}. "
            "Time must be HH:MM or HH:MM:SS"
        )
    hour = int(time_match.group(1))
    minute = int(time_match.group(2))
    second_str = time_match.group(3)
    if second_str is not None and int(second_str) != 0:
        raise units.UnitError(
            f"spec '{spec_name}' has unsupported on_calendar expression: {expr}. "
            "Seconds must be 00"
        )

    # Weekday name -> launchd weekday number (Sun=0, Mon=1, ..., Sat=6)
    day_map = {"Sun": 0, "Mon": 1, "Tue": 2, "Wed": 3, "Thu": 4, "Fri": 5, "Sat": 6}

    def _weekday_number(name: str) -> int:
        if name not in day_map:
            raise units.UnitError(
                f"spec '{spec_name}' has unsupported on_calendar expression: {expr}. "
                "DAYS must be a weekday name (Sun, Mon, Tue, Wed, Thu, Fri, Sat), "
                "comma-separated list, or range (e.g. Mon..Fri)"
            )
        return day_map[name]

    # Parse date part
    if date_part == "*-*-*":
        # Daily — no weekday constraint
        return {"Hour": hour, "Minute": minute}

    # Check for range: Mon..Fri
    range_match = re.fullmatch(r"(\w+)\.\.(\w+)", date_part)
    if range_match:
        start_name, end_name = range_match.group(1), range_match.group(2)
        start_wd = _weekday_number(start_name)
        end_wd = _weekday_number(end_name)
        # Build list of weekdays from start to end (wrapping around if needed)
        weekdays = []
        current = start_wd
        while True:
            weekdays.append({"Weekday": current, "Hour": hour, "Minute": minute})
            if current == end_wd:
                break
            current = (current + 1) % 7
        return weekdays

    # Check for comma-separated list: Mon,Wed,Fri
    if "," in date_part:
        names = date_part.split(",")
        weekdays = []
        for name in names:
            wd = _weekday_number(name.strip())
            weekdays.append({"Weekday": wd, "Hour": hour, "Minute": minute})
        return weekdays

    # Single weekday
    wd = _weekday_number(date_part)
    return {"Weekday": wd, "Hour": hour, "Minute": minute}


def plist_for(spec: units.DaemonSpec) -> dict[str, Any] | None:
    """Return a launchd plist dictionary for a spec, or None if disabled."""
    if not spec.enabled:
        return None

    # Validate command[0] is absolute, same as units.exec_start
    first = spec.command[0] if spec.command else ""
    if not os.path.isabs(first):
        if not spec.cwd or not os.path.isabs(spec.cwd):
            raise units.UnitError(
                f"{spec.name}.command[0] must be absolute, or {spec.name}.cwd must be absolute"
            )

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
    # Add the standard Faraday environment variables
    env_vars["PYTHONUNBUFFERED"] = "1"
    env_vars["FARADAY_APPROVAL"] = spec.approval
    env_vars["FARADAY_GPU_POLICY"] = spec.gpu_policy
    env_vars["FARADAY_UNIT"] = spec.name
    # Add FARADAY_MODEL if the spec has a model set
    if spec.model:
        env_vars["FARADAY_MODEL"] = spec.model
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

    # Raise the open-file limit: macOS defaults to 256, which is too low for
    # jobs that open many sockets and files. Linux units get 1024+ by default.
    plist["SoftResourceLimits"] = {"NumberOfFiles": 4096}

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
    (Path.home() / "Library" / "Logs" / "Faraday").mkdir(parents=True, exist_ok=True)

    written: list[str] = []
    unchanged: list[str] = []
    removed: list[str] = []
    disabled: list[str] = []
    linked: list[str] = []
    changed_files: set[str] = set()
    new_files: set[str] = set()
    failed: list[dict[str, str]] = []
    started: list[str] = []
    restarted: list[str] = []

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
            # Refuse to replace a plist that does not carry our FARADAY_UNIT marker.
            # UnitError is a ValueError, so it is raised outside the parse's try.
            try:
                existing_plist = plistlib.loads(existing_bytes)
            except (plistlib.InvalidFileException, OSError, ValueError) as exc:
                raise units.UnitError(
                    f"refusing to replace {plist_path.name}: "
                    f"existing plist is not valid: {exc}"
                ) from exc
            env_vars = existing_plist.get("EnvironmentVariables", {}) if isinstance(existing_plist, dict) else {}
            if not isinstance(env_vars, dict) or "FARADAY_UNIT" not in env_vars:
                raise units.UnitError(
                    f"refusing to replace {plist_path.name}: "
                    "existing plist does not carry FARADAY_UNIT marker"
                )
            if existing_bytes == plist_bytes:
                unchanged.append(plist_path.name)
                continue

        # Write the plist
        plist_path.write_bytes(plist_bytes)
        written.append(plist_path.name)
        changed_files.add(label(spec))
        if not existed_before:
            new_files.add(label(spec))

    # Remove plists for specs that are no longer in the declaration or are disabled
    for candidate in sorted(agents_dir.glob("dev.faraday.*.plist")):
        # Only touch plists that carry our FARADAY_UNIT marker
        try:
            plist_data = plistlib.loads(candidate.read_bytes())
            env_vars = plist_data.get("EnvironmentVariables", {})
            if "FARADAY_UNIT" not in env_vars:
                continue
            unit_name = env_vars["FARADAY_UNIT"]
        except (plistlib.InvalidFileException, OSError, ValueError, AttributeError):
            continue
        if scope is not None and unit_name not in scope:
            continue  # `only` limits what this apply acts on

        # If this spec is no longer declared or is disabled, remove it
        spec_for_this_plist = next((s for s in specs if s.name == unit_name), None)
        should_remove = False
        if spec_for_this_plist is None:
            # Spec is gone from the declaration
            should_remove = True
        elif not spec_for_this_plist.enabled:
            # Spec is disabled
            should_remove = True

        if should_remove:
            # Boot out the agent if run is true
            if run:
                call = runner or _default_runner
                uid = os.getuid()
                # A bootout of an agent that is not loaded fails; the plist goes either way.
                call(["launchctl", "bootout", f"gui/{uid}/{candidate.stem}"])

            # Delete the plist file
            candidate.unlink()
            if spec_for_this_plist is None:
                removed.append(candidate.name)
            else:
                # Disabled spec
                disabled.append(candidate.name)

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

            # Bootout first, only if this is not a new file. Exit 3 ("No such process") means the
            # agent was not loaded, which is fine: the bootstrap below loads the new plist.
            if spec_label not in new_files:
                bootout_result = call(
                    ["launchctl", "bootout", f"gui/{uid}", str(plist_path)]
                )
                if bootout_result.returncode not in (0, _BOOTOUT_NOT_LOADED):
                    stderr_text = (bootout_result.stderr or bootout_result.stdout or "").strip()
                    first_line = stderr_text.split("\n")[0] if stderr_text else "bootout failed"
                    failed.append({"unit": spec_label, "error": first_line})
                    continue

            # Bootstrap
            bootstrap_result = call(
                ["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)]
            )
            if bootstrap_result.returncode != 0:
                stderr_text = (bootstrap_result.stderr or bootstrap_result.stdout or "").strip()
                first_line = stderr_text.split("\n")[0] if stderr_text else "bootstrap failed"
                failed.append({"unit": spec_label, "error": first_line})
            else:
                # Track whether this is a new start or a restart
                if spec_label in new_files:
                    started.append(spec_label)
                else:
                    restarted.append(spec_label)

    return units.ApplyReport(
        written=tuple(written),
        unchanged=tuple(unchanged),
        removed=tuple(removed),
        linked=tuple(linked),
        reloaded=False,
        restarted=tuple(restarted),
        started=tuple(started),
        enabled=(),
        disabled=tuple(disabled),
        failed=tuple(failed),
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

    # Check for orphaned plists (only those with our prefix and FARADAY_UNIT)
    if agents_dir.is_dir():
        for candidate in sorted(agents_dir.glob("dev.faraday.*.plist")):
            stem = candidate.stem
            # Check if this plist has FARADAY_UNIT in its EnvironmentVariables
            try:
                plist_data = plistlib.loads(candidate.read_bytes())
            except (plistlib.InvalidFileException, OSError, ValueError):
                # If we can't parse it, don't count it as orphaned
                continue
            env_vars = plist_data.get("EnvironmentVariables", {})
            if "FARADAY_UNIT" in env_vars:
                # This plist carries our marker; check if it's expected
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
            # Check each agent individually with launchctl print
            for spec in specs:
                if not spec.enabled:
                    continue

                spec_label = label(spec)
                probe_result = call(["launchctl", "print", f"gui/{uid}/{spec_label}"])
                if probe_result.returncode != 0:
                    not_running.append(
                        {
                            "unit": spec_label,
                            "active": "unknown",
                            "failed": False,
                            "reason": "not loaded",
                        }
                    )

            # launchd answered every probe; agents it does not know are listed in not_running.
            available, detail = True, ""
        except (OSError, subprocess.TimeoutExpired) as exc:
            available, detail = False, str(exc)

        manager = {"checked": True, "available": available, "detail": detail}

    ok = not (missing or stale or orphaned or not_running)
    if check_manager and not manager["available"]:
        ok = False

    # Check for timeout_s notes
    notes: list[str] = []
    for spec in specs:
        if spec.enabled and spec.timeout_s:
            notes.append(f"{spec.name}: timeout_s={spec.timeout_s} is not enforced on macOS")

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
        "notes": notes,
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


def stop(spec: units.DaemonSpec, *, runner: Runner | None = None) -> dict[str, Any]:
    """Stop a launchd agent; same report shape as units.stop."""
    call = runner or _default_runner
    uid = os.getuid()
    spec_label = label(spec)
    try:
        result = call(["launchctl", "bootout", f"gui/{uid}/{spec_label}"])
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "units": [{"unit": spec_label, "ok": False, "reason": str(exc)}]}
    if result.returncode == _BOOTOUT_NOT_LOADED:
        return {"ok": True, "units": [{"unit": spec_label, "ok": True, "reason": "not installed; nothing to stop"}]}
    if result.returncode != 0:
        reason = (result.stderr or "").strip()
        return {"ok": False, "units": [{"unit": spec_label, "ok": False, "reason": reason}]}
    return {"ok": True, "units": [{"unit": spec_label, "ok": True, "reason": ""}]}


def runtime(specs: Iterable[units.DaemonSpec], *, runner: Runner | None = None) -> list[dict[str, Any]]:
    """Return one row per spec with the same keys as units.runtime rows."""
    specs = list(specs)
    call = runner or _default_runner
    uid = os.getuid()
    rows: list[dict[str, Any]] = []
    for spec in specs:
        spec_label = label(spec)
        row: dict[str, Any] = {
            "name": spec.name,
            "unit": spec.unit,
            "managed_unit": spec_label,
            "active": "unknown",
            "sub": "",
            "pid": None,
            "since": None,
            "file_state": "",
            "installed": False,
            "next_run": None,
            "service_active": "unknown",
            "service_result": "",
            "detail": "",
        }
        try:
            result = call(["launchctl", "print", f"gui/{uid}/{spec_label}"])
        except (OSError, subprocess.SubprocessError) as exc:
            row["active"] = "unknown"
            row["detail"] = str(exc)
            rows.append(row)
            continue
        if result.returncode == 113:
            # Agent is not loaded. Check if plist exists.
            agents_dir = Path.home() / "Library" / "LaunchAgents"
            plist_path = agents_dir / f"{spec_label}.plist"
            row["active"] = "inactive"
            row["sub"] = "not loaded"
            row["pid"] = None
            row["installed"] = plist_path.exists()
            row["file_state"] = "enabled" if plist_path.exists() else ""
            rows.append(row)
            continue
        if result.returncode != 0:
            row["active"] = "unknown"
            row["detail"] = (result.stderr or "").strip()
            rows.append(row)
            continue
        # Exit 0: parse the output.
        row["installed"] = True
        row["file_state"] = "enabled"
        state_text = ""
        pid_val: int | None = None
        last_exit_code = ""
        for line in (result.stdout or "").splitlines():
            stripped = line.strip()
            if stripped.startswith("state = "):
                state_text = stripped[len("state = "):]
            elif stripped.startswith("pid = "):
                try:
                    pid_val = int(stripped[len("pid = "):])
                    if pid_val == 0:
                        pid_val = None
                except ValueError:
                    pid_val = None
            elif stripped.startswith("last exit code = "):
                last_exit_code = stripped[len("last exit code = "):]
        running = state_text == "running"
        if spec.cadence.tier == "continuous":
            row["active"] = "active" if running else "inactive"
            row["sub"] = state_text
        else:
            # A loaded scheduled agent is a timer waiting for its next run, which
            # systemd reports as active/waiting; the job itself runs only now and then.
            row["active"] = "active"
            row["sub"] = "running" if running else "waiting"
        row["pid"] = pid_val
        if last_exit_code == "0" or last_exit_code == "(never exited)":
            row["service_result"] = "success"
        else:
            row["service_result"] = "exit-code"
        row["service_active"] = "active" if running else "inactive"
        rows.append(row)
    return rows

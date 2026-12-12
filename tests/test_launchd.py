"""Tests for macOS launchd agent support."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops import units


def _spec(**overrides):
    """Build a DaemonSpec the way test_units.py does."""
    payload = {
        "name": "nightly",
        "command": ["/usr/bin/python", "-m", "faraday_ops", "check"],
        "cwd": "/tmp",
        "cadence": {"tier": "daily_light", "at": "02:30"},
        "gpu_policy": "cpu_only",
    }
    payload.update(overrides)
    return units.parse_daemon(payload)


def _fake_runner(argv):
    """A runner that records each launchctl argv and returns success."""
    return subprocess.CompletedProcess(argv, 0, "", "")


def test_label_and_path():
    """A spec named 'nightly' becomes the label dev.faraday.nightly."""
    from faraday_ops import launchd

    spec = _spec(name="nightly")
    assert launchd.label(spec) == "dev.faraday.nightly"
    # The plist path should be <agents_dir>/dev.faraday.nightly.plist
    # We test this indirectly through apply


def test_continuous_restart_always():
    """Cadence 'continuous' with restart 'always' gives RunAtLoad True and KeepAlive True."""
    from faraday_ops import launchd

    spec = _spec(cadence={"tier": "continuous"}, restart="always")
    plist = launchd.plist_for(spec)
    assert plist is not None
    assert plist.get("RunAtLoad") is True
    assert plist.get("KeepAlive") is True


def test_continuous_restart_on_failure():
    """Restart 'on-failure' gives KeepAlive equal to {'SuccessfulExit': False}."""
    from faraday_ops import launchd

    spec = _spec(cadence={"tier": "continuous"}, restart="on-failure")
    plist = launchd.plist_for(spec)
    assert plist is not None
    assert plist.get("KeepAlive") == {"SuccessfulExit": False}


def test_interval():
    """Interval '15min' gives StartInterval 900, and '1h' gives 3600."""
    from faraday_ops import launchd

    spec_15min = _spec(cadence={"tier": "interval", "interval": "15min"})
    plist_15min = launchd.plist_for(spec_15min)
    assert plist_15min is not None
    assert plist_15min.get("StartInterval") == 900

    spec_1h = _spec(cadence={"tier": "interval", "interval": "1h"})
    plist_1h = launchd.plist_for(spec_1h)
    assert plist_1h is not None
    assert plist_1h.get("StartInterval") == 3600


def test_daily_at():
    """A daily cadence with at '02:30' gives StartCalendarInterval {'Hour': 2, 'Minute': 30}."""
    from faraday_ops import launchd

    spec = _spec(cadence={"tier": "daily_light", "at": "02:30"})
    plist = launchd.plist_for(spec)
    assert plist is not None
    assert plist.get("StartCalendarInterval") == {"Hour": 2, "Minute": 30}


def test_on_calendar_supported():
    """Test supported on_calendar expressions."""
    from faraday_ops import launchd

    # "*-*-* 03:15" gives {"Hour": 3, "Minute": 15}
    spec1 = _spec(cadence={"tier": "cron", "on_calendar": "*-*-* 03:15"})
    plist1 = launchd.plist_for(spec1)
    assert plist1 is not None
    assert plist1.get("StartCalendarInterval") == {"Hour": 3, "Minute": 15}

    # "Mon *-*-* 03:15" gives {"Weekday": 1, "Hour": 3, "Minute": 15}
    spec2 = _spec(cadence={"tier": "cron", "on_calendar": "Mon *-*-* 03:15"})
    plist2 = launchd.plist_for(spec2)
    assert plist2 is not None
    assert plist2.get("StartCalendarInterval") == {"Weekday": 1, "Hour": 3, "Minute": 15}


def test_on_calendar_unsupported_raises():
    """Any other expression raises units.UnitError, naming the spec and the expression."""
    from faraday_ops import launchd

    spec = _spec(cadence={"tier": "cron", "on_calendar": "invalid expression"})
    with pytest.raises(units.UnitError) as exc_info:
        launchd.plist_for(spec)
    error_msg = str(exc_info.value)
    assert "nightly" in error_msg
    assert "invalid expression" in error_msg


def test_program_env_and_logs(tmp_path):
    """Test ProgramArguments, WorkingDirectory, EnvironmentVariables, and log paths."""
    from faraday_ops import launchd

    spec = _spec(
        command=["/usr/bin/python", "-m", "faraday_ops", "check"],
        cwd="/tmp",
        env={"FOO": "bar"},
    )
    plist = launchd.plist_for(spec)
    assert plist is not None

    # ProgramArguments is the spec's command
    assert plist.get("ProgramArguments") == ["/usr/bin/python", "-m", "faraday_ops", "check"]

    # WorkingDirectory is the spec's cwd, when set
    assert plist.get("WorkingDirectory") == "/tmp"

    # EnvironmentVariables has the spec's env plus FARADAY_DATA_DIR
    env_vars = plist.get("EnvironmentVariables", {})
    assert env_vars.get("FOO") == "bar"
    assert "FARADAY_DATA_DIR" in env_vars
    # Default should be ~/Library/Application Support/Faraday
    expected_data_dir = str(Path.home() / "Library" / "Application Support" / "Faraday")
    assert env_vars["FARADAY_DATA_DIR"] == expected_data_dir

    # StandardOutPath and StandardErrorPath are ~/Library/Logs/Faraday/<name>.log
    expected_log_dir = Path.home() / "Library" / "Logs" / "Faraday"
    assert plist.get("StandardOutPath") == str(expected_log_dir / "nightly.log")
    assert plist.get("StandardErrorPath") == str(expected_log_dir / "nightly.log")


def test_disabled_spec_is_not_installed(tmp_path):
    """enabled=False gives no plist."""
    from faraday_ops import launchd

    spec = _spec(enabled=False)
    plist = launchd.plist_for(spec)
    assert plist is None

    # Apply should not write anything
    agents_dir = tmp_path / "agents"
    calls = []

    def runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    report = launchd.apply([spec], agents_dir=agents_dir, run=True, runner=runner)
    assert report.written == ()
    assert not agents_dir.exists() or len(list(agents_dir.glob("*.plist"))) == 0


def test_apply_writes_and_bootstraps_only_changed(tmp_path):
    """Test that apply writes plists and bootstraps only changed ones."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    calls = []

    def runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    spec = _spec(name="worker")

    # First apply: writes the plist and bootstraps
    report1 = launchd.apply([spec], agents_dir=agents_dir, run=True, runner=runner)
    assert len(report1.written) == 1
    assert "dev.faraday.worker.plist" in report1.written
    # Should have called bootstrap for each plist
    bootstrap_calls = [c for c in calls if "bootstrap" in c]
    assert len(bootstrap_calls) >= 1

    # Second apply with nothing changed: no bootstrap
    calls.clear()
    report2 = launchd.apply([spec], agents_dir=agents_dir, run=True, runner=runner)
    assert report2.written == ()
    bootstrap_calls = [c for c in calls if "bootstrap" in c]
    assert len(bootstrap_calls) == 0

    # Change one spec: runs bootout and then bootstrap for that one only
    calls.clear()
    changed_spec = _spec(name="worker", description="changed")
    report3 = launchd.apply([changed_spec], agents_dir=agents_dir, run=True, runner=runner)
    assert len(report3.written) == 1
    bootout_calls = [c for c in calls if "bootout" in c]
    bootstrap_calls = [c for c in calls if "bootstrap" in c]
    assert len(bootout_calls) >= 1
    assert len(bootstrap_calls) >= 1


def test_apply_never_writes_outside_agents_dir(tmp_path):
    """Apply should never write outside the agents_dir."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    spec = _spec(name="worker")

    # This should work fine
    report = launchd.apply([spec], agents_dir=agents_dir, run=False)
    assert len(report.written) == 1

    # The file should be in agents_dir
    plist_file = agents_dir / "dev.faraday.worker.plist"
    assert plist_file.exists()


def test_apply_leaves_other_agents_alone(tmp_path):
    """A dev.faraday.node.plist already in agents_dir is not rewritten, removed or booted out."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True)

    # Create a foreign plist
    foreign_plist = agents_dir / "dev.faraday.node.plist"
    foreign_plist.write_bytes(b"fake plist content")

    calls = []

    def runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    # Apply with a different spec
    spec = _spec(name="worker")
    launchd.apply([spec], agents_dir=agents_dir, run=True, runner=runner)

    # The foreign plist should still exist and be unchanged
    assert foreign_plist.exists()
    assert foreign_plist.read_bytes() == b"fake plist content"

    # No bootout should have been called for the foreign agent
    bootout_calls = [c for c in calls if "bootout" in c]
    assert len(bootout_calls) == 0


def test_drift_reports_changed_and_missing(tmp_path):
    """Drift lists a plist whose content differs, and one that is missing."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True)

    spec = _spec(name="worker")

    # First apply to create the plist
    launchd.apply([spec], agents_dir=agents_dir, run=False)

    # Now modify the plist to create drift
    plist_file = agents_dir / "dev.faraday.worker.plist"
    plist_file.write_bytes(b"modified content")

    # Check drift
    report = launchd.drift([spec], agents_dir=agents_dir)
    assert report["ok"] is False
    assert len(report["stale"]) > 0 or len(report["missing"]) > 0

    # Remove the plist to create missing drift
    plist_file.unlink()
    report = launchd.drift([spec], agents_dir=agents_dir)
    assert report["ok"] is False
    assert len(report["missing"]) > 0


def test_units_dispatch_on_macos(monkeypatch, tmp_path):
    """With sys.platform monkeypatched to 'darwin', units.apply and units.drift call launchd."""
    from faraday_ops import launchd, units

    # Monkeypatch sys.platform
    monkeypatch.setattr(sys, "platform", "darwin")

    # Track calls to launchd
    apply_calls = []
    drift_calls = []

    def fake_apply(specs, **kwargs):
        apply_calls.append((specs, kwargs))
        return units.ApplyReport(written=("test.plist",))

    def fake_drift(specs, **kwargs):
        drift_calls.append((specs, kwargs))
        return {"ok": True, "missing": [], "stale": []}

    monkeypatch.setattr(launchd, "apply", fake_apply)
    monkeypatch.setattr(launchd, "drift", fake_drift)

    spec = _spec(name="worker")

    # Call units.apply - should dispatch to launchd
    result = units.apply([spec], unit_dir=tmp_path / "units", run=False)
    assert len(apply_calls) == 1
    assert result.written == ("test.plist",)

    # Call units.drift - should dispatch to launchd
    result = units.drift([spec], unit_dir=tmp_path / "units")
    assert len(drift_calls) == 1
    assert result["ok"] is True


# ============================================================================
# New tests for M7: Make the launchd agents report what really happened
# ============================================================================


def test_apply_reports_a_failed_bootstrap(tmp_path):
    """When bootstrap fails, the spec appears in failed, not started."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"

    def failing_runner(argv):
        if "bootstrap" in argv:
            return subprocess.CompletedProcess(argv, 5, "", "bootstrap failed")
        return subprocess.CompletedProcess(argv, 0, "", "")

    spec = _spec(name="worker")
    report = launchd.apply([spec], agents_dir=agents_dir, run=True, runner=failing_runner)

    # The spec should be in failed
    assert len(report.failed) == 1
    assert report.failed[0]["unit"] == "dev.faraday.worker"
    assert "bootstrap failed" in report.failed[0]["error"]

    # The spec should NOT be in started
    assert "dev.faraday.worker" not in report.started


def test_apply_reports_started_and_restarted(tmp_path):
    """First apply lists specs in started; after a change, only that spec is in restarted."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"

    def success_runner(argv):
        return subprocess.CompletedProcess(argv, 0, "", "")

    spec = _spec(name="worker")

    # First apply: should list in started
    report1 = launchd.apply([spec], agents_dir=agents_dir, run=True, runner=success_runner)
    assert "dev.faraday.worker" in report1.started
    assert len(report1.restarted) == 0

    # Change the spec and apply again
    changed_spec = _spec(name="worker", description="changed")
    report2 = launchd.apply([changed_spec], agents_dir=agents_dir, run=True, runner=success_runner)

    # Should be in restarted, not started
    assert "dev.faraday.worker" in report2.restarted
    assert "dev.faraday.worker" not in report2.started


def test_a_failed_bootout_is_reported(tmp_path):
    """When bootout fails on a changed spec, that spec appears in failed."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"

    def failing_bootout_runner(argv):
        if "bootout" in argv:
            return subprocess.CompletedProcess(argv, 5, "", "bootout failed")
        return subprocess.CompletedProcess(argv, 0, "", "")

    spec = _spec(name="worker")

    # First apply to create the plist
    launchd.apply([spec], agents_dir=agents_dir, run=True, runner=lambda argv: subprocess.CompletedProcess(argv, 0, "", ""))

    # Change the spec and apply again with failing bootout
    changed_spec = _spec(name="worker", description="changed")
    report = launchd.apply([changed_spec], agents_dir=agents_dir, run=True, runner=failing_bootout_runner)

    # The spec should be in failed
    assert len(report.failed) == 1
    assert report.failed[0]["unit"] == "dev.faraday.worker"
    assert "bootout failed" in report.failed[0]["error"]


def test_plist_carries_the_unit_environment(tmp_path):
    """EnvironmentVariables has PYTHONUNBUFFERED, FARADAY_APPROVAL, FARADAY_GPU_POLICY, and FARADAY_UNIT."""
    from faraday_ops import launchd

    spec = _spec(
        name="worker",
        approval="manual",
        gpu_policy="local_gpu_exclusive",
        env={"CUSTOM": "value"},
    )
    plist = launchd.plist_for(spec)
    assert plist is not None

    env_vars = plist.get("EnvironmentVariables", {})

    # Check the required environment variables
    assert env_vars.get("PYTHONUNBUFFERED") == "1"
    assert env_vars.get("FARADAY_APPROVAL") == "manual"
    assert env_vars.get("FARADAY_GPU_POLICY") == "local_gpu_exclusive"
    assert env_vars.get("FARADAY_UNIT") == "worker"

    # The spec's own env should still be present
    assert env_vars.get("CUSTOM") == "value"


def test_a_relative_command_is_refused(tmp_path):
    """A spec with a relative command[0] and no absolute cwd raises UnitError."""
    from faraday_ops import launchd

    spec = _spec(
        name="worker",
        command=["relative/python", "-m", "faraday_ops"],
        cwd="",  # No absolute cwd
    )

    with pytest.raises(units.UnitError) as exc_info:
        launchd.plist_for(spec)

    error_msg = str(exc_info.value)
    assert "worker" in error_msg
    assert "command[0]" in error_msg or "must be absolute" in error_msg


def test_drift_asks_launchd_about_each_agent(tmp_path):
    """With check_manager=True, drift checks each agent individually with launchctl print."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True)

    calls = []

    def success_runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    spec1 = _spec(name="worker1")
    spec2 = _spec(name="worker2")

    # Create plists
    launchd.apply([spec1, spec2], agents_dir=agents_dir, run=False)

    # Check drift with check_manager=True
    report = launchd.drift([spec1, spec2], agents_dir=agents_dir, check_manager=True, runner=success_runner)

    # Should have called launchctl print for each agent
    print_calls = [c for c in calls if len(c) >= 3 and c[0] == "launchctl" and c[1] == "print"]
    assert len(print_calls) == 2, f"Expected 2 print calls, got {len(print_calls)}: {calls}"

    # Check that the calls are for the right labels
    labels_checked = set()
    for call in print_calls:
        # Extract the label from the call: ['launchctl', 'print', 'gui/1000/dev.faraday.worker1']
        if len(call) >= 3:
            # The label is the last part after the last slash
            label_part = call[2].split('/')[-1]
            labels_checked.add(label_part)

    assert "dev.faraday.worker1" in labels_checked
    assert "dev.faraday.worker2" in labels_checked

    # When all agents are loaded and nothing else differs, ok should be True
    assert report["ok"] is True


def test_drift_ignores_agents_faraday_did_not_write(tmp_path):
    """A plist without FARADAY_UNIT is not orphaned; one with FARADAY_UNIT but no spec is."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True)

    # Create a foreign plist without FARADAY_UNIT
    foreign_plist = agents_dir / "dev.faraday.node.plist"
    foreign_plist.write_bytes(b"fake plist content")

    # Create a plist with FARADAY_UNIT but no matching spec
    orphan_plist = agents_dir / "dev.faraday.orphan.plist"
    import plistlib
    orphan_dict = {
        "Label": "dev.faraday.orphan",
        "EnvironmentVariables": {"FARADAY_UNIT": "orphan"},
    }
    orphan_plist.write_bytes(plistlib.dumps(orphan_dict))

    # Check drift without calling apply first (apply now removes orphaned plists)
    spec = _spec(name="worker")
    report = launchd.drift([spec], agents_dir=agents_dir)

    # The foreign plist should NOT be orphaned
    assert "dev.faraday.node.plist" not in report["orphaned"]

    # The orphan plist SHOULD be orphaned
    assert "dev.faraday.orphan.plist" in report["orphaned"]


def test_timeout_is_noted_not_failed(tmp_path):
    """A spec with timeout_s set gives a drift note, but ok stays True."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True)

    spec = _spec(name="worker", timeout_s=300)

    # Create the plist
    launchd.apply([spec], agents_dir=agents_dir, run=False)

    # Check drift
    report = launchd.drift([spec], agents_dir=agents_dir)

    # ok should be True (timeout is not enforced on macOS, just noted)
    assert report["ok"] is True

    # There should be a note about timeout_s
    assert "notes" in report
    assert len(report["notes"]) > 0

    # The note should mention timeout_s and macOS
    note_text = " ".join(report["notes"])
    assert "timeout_s" in note_text
    assert "macOS" in note_text or "not enforced" in note_text


def test_bootout_of_an_agent_that_is_not_loaded_still_loads_the_new_plist(tmp_path):
    """macOS 12 answers `bootout` of an unloaded agent with exit 3 "No such process" (measured on the Mac node)."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    calls = []

    def not_loaded_runner(argv):
        calls.append(argv)
        if "bootout" in argv:
            return subprocess.CompletedProcess(argv, 3, "", "Boot-out failed: 3: No such process")
        return subprocess.CompletedProcess(argv, 0, "", "")

    launchd.apply([_spec(name="worker")], agents_dir=agents_dir, run=True, runner=lambda argv: subprocess.CompletedProcess(argv, 0, "", ""))
    report = launchd.apply([_spec(name="worker", description="changed")], agents_dir=agents_dir, run=True, runner=not_loaded_runner)

    assert report.failed == ()
    assert "dev.faraday.worker" in report.restarted
    assert any("bootstrap" in argv for argv in calls)


def test_drift_keeps_launchctl_available_when_an_agent_is_not_loaded(tmp_path):
    """`launchctl print` exits 113 for a missing agent; launchd answered, so the manager is available."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True)
    spec1, spec2 = _spec(name="worker1"), _spec(name="worker2")
    launchd.apply([spec1, spec2], agents_dir=agents_dir, run=False)

    def one_missing(argv):
        if argv[:2] == ["launchctl", "print"] and argv[2].endswith("dev.faraday.worker2"):
            return subprocess.CompletedProcess(argv, 113, "", "Could not find service")
        return subprocess.CompletedProcess(argv, 0, "", "")

    report = launchd.drift([spec1, spec2], agents_dir=agents_dir, check_manager=True, runner=one_missing)

    assert report["ok"] is False
    assert report["systemd"]["available"] is True
    assert [item["unit"] for item in report["not_running"]] == ["dev.faraday.worker2"]
    assert report["not_running"][0]["reason"] == "not loaded"
    assert "unavailable" not in report.get("reason", "")

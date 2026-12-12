"""Tests for launchd parity with systemd: calendar, model, refusing hand-written agents, removal."""
from __future__ import annotations

import subprocess

import pytest

from faraday_ops import units


def _spec(**overrides):
    """Build a DaemonSpec the way test_launchd.py does."""
    payload = {
        "name": "nightly",
        "command": ["/usr/bin/python", "-m", "faraday_ops", "check"],
        "cwd": "/tmp",
        "cadence": {"tier": "daily_light", "at": "02:30"},
        "gpu_policy": "cpu_only",
    }
    payload.update(overrides)
    return units.parse_daemon(payload)


def test_calendar_accepts_seconds_and_a_weekday():
    """'Mon *-*-* 04:15:00' gives {"Weekday": 1, "Hour": 4, "Minute": 15}."""
    from faraday_ops import launchd

    spec = _spec(cadence={"tier": "cron", "on_calendar": "Mon *-*-* 04:15:00"})
    plist = launchd.plist_for(spec)
    assert plist is not None
    assert plist.get("StartCalendarInterval") == {"Weekday": 1, "Hour": 4, "Minute": 15}


def test_calendar_accepts_a_weekday_range():
    """'Mon..Fri *-*-* 09:00' gives a list of 5 dicts with Weekday 1 to 5, each Hour 9 and Minute 0."""
    from faraday_ops import launchd

    spec = _spec(cadence={"tier": "cron", "on_calendar": "Mon..Fri *-*-* 09:00"})
    plist = launchd.plist_for(spec)
    assert plist is not None
    calendar = plist.get("StartCalendarInterval")
    assert isinstance(calendar, list)
    assert len(calendar) == 5
    for i, entry in enumerate(calendar):
        assert entry["Weekday"] == i + 1
        assert entry["Hour"] == 9
        assert entry["Minute"] == 0


def test_calendar_refuses_seconds_that_are_not_zero():
    """'*-*-* 04:15:30' raises units.UnitError."""
    from faraday_ops import launchd

    spec = _spec(cadence={"tier": "cron", "on_calendar": "*-*-* 04:15:30"})
    with pytest.raises(units.UnitError) as exc_info:
        launchd.plist_for(spec)
    error_msg = str(exc_info.value)
    assert "nightly" in error_msg
    assert "Seconds must be 00" in error_msg


def test_the_model_reaches_the_agent():
    """A spec with model 'qwen4:14b' gives a plist whose EnvironmentVariables['FARADAY_MODEL'] == 'qwen4:14b'."""
    from faraday_ops import launchd

    spec = _spec(model="qwen4:14b")
    plist = launchd.plist_for(spec)
    assert plist is not None
    env_vars = plist.get("EnvironmentVariables", {})
    assert env_vars.get("FARADAY_MODEL") == "qwen4:14b"


def test_apply_refuses_to_replace_a_hand_written_agent(tmp_path):
    """A plist without FARADAY_UNIT already sits at the spec's path. apply raises UnitError matching 'refusing to replace', and the file's bytes are unchanged."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True)

    # Create a hand-written plist without FARADAY_UNIT
    hand_written = agents_dir / "dev.faraday.worker.plist"
    original_bytes = b"fake hand-written plist content"
    hand_written.write_bytes(original_bytes)

    spec = _spec(name="worker")

    with pytest.raises(units.UnitError) as exc_info:
        launchd.apply([spec], agents_dir=agents_dir, run=False)

    error_msg = str(exc_info.value)
    assert "refusing to replace" in error_msg

    # The file should be unchanged
    assert hand_written.read_bytes() == original_bytes


def test_apply_removes_an_agent_the_declaration_no_longer_owns(tmp_path):
    """Apply specs a and b, then apply only a. 'dev.faraday.b.plist' is in report.removed, the file is gone, and the runner saw an argv that starts with 'launchctl bootout' and ends with 'dev.faraday.b'."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    calls = []

    def runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    spec_a = _spec(name="agent-a")
    spec_b = _spec(name="agent-b")

    # First apply: both a and b
    report1 = launchd.apply([spec_a, spec_b], agents_dir=agents_dir, run=True, runner=runner)
    assert len(report1.written) == 2

    # Second apply: only a
    calls.clear()
    report2 = launchd.apply([spec_a], agents_dir=agents_dir, run=True, runner=runner)

    # b should be in removed
    assert "dev.faraday.agent-b.plist" in report2.removed

    # The file should be gone
    assert not (agents_dir / "dev.faraday.agent-b.plist").exists()

    # The runner should have seen a bootout for b
    bootout_calls = [c for c in calls if "bootout" in c]
    assert len(bootout_calls) >= 1
    # Find the bootout for b
    b_bootout = [c for c in bootout_calls if "dev.faraday.agent-b" in c[-1]]
    assert len(b_bootout) >= 1


def test_disabling_an_agent_boots_it_out_and_reports_it(tmp_path):
    """Apply a enabled, then a disabled. 'dev.faraday.a.plist' is in report.disabled, and the file is gone."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    calls = []

    def runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    spec_enabled = _spec(name="agent-a")
    spec_disabled = _spec(name="agent-a", enabled=False)

    # First apply: enabled
    report1 = launchd.apply([spec_enabled], agents_dir=agents_dir, run=True, runner=runner)
    assert len(report1.written) == 1

    # Second apply: disabled
    calls.clear()
    report2 = launchd.apply([spec_disabled], agents_dir=agents_dir, run=True, runner=runner)

    # a should be in disabled
    assert "dev.faraday.agent-a.plist" in report2.disabled

    # The file should be gone
    assert not (agents_dir / "dev.faraday.agent-a.plist").exists()


def test_an_agent_faraday_did_not_write_is_left_alone(tmp_path):
    """dev.faraday.node.plist without FARADAY_UNIT sits in the folder. apply([]) leaves it in place, and report.removed == ()."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True)

    # Create a foreign plist without FARADAY_UNIT
    foreign_plist = agents_dir / "dev.faraday.node.plist"
    foreign_bytes = b"fake foreign plist content"
    foreign_plist.write_bytes(foreign_bytes)

    # Apply with no specs
    report = launchd.apply([], agents_dir=agents_dir, run=False)

    # The foreign plist should still exist and be unchanged
    assert foreign_plist.exists()
    assert foreign_plist.read_bytes() == foreign_bytes

    # No removals
    assert report.removed == ()

def test_apply_with_only_leaves_agents_outside_it_alone(tmp_path):
    """`only` limits what apply acts on; an agent outside it is neither booted out nor deleted."""
    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    calls = []

    def runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    spec_a, spec_b = _spec(name="agent-a"), _spec(name="agent-b")
    launchd.apply([spec_a, spec_b], agents_dir=agents_dir, run=True, runner=runner)
    calls.clear()
    report = launchd.apply([spec_a], agents_dir=agents_dir, run=True, runner=runner, only=["agent-a"])

    assert report.removed == ()
    assert (agents_dir / "dev.faraday.agent-b.plist").exists()
    assert not [c for c in calls if "bootout" in c and c[-1].endswith("dev.faraday.agent-b")]


def test_refusing_a_hand_written_agent_names_the_missing_marker(tmp_path):
    """The refusal says the marker is missing; it must not be reworded as an invalid plist."""
    import plistlib

    from faraday_ops import launchd

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    spec = _spec(name="agent-a")
    (agents_dir / "dev.faraday.agent-a.plist").write_bytes(plistlib.dumps({"Label": "dev.faraday.agent-a"}))

    with pytest.raises(units.UnitError) as caught:
        launchd.apply([spec], agents_dir=agents_dir, run=False)
    assert "does not carry FARADAY_UNIT" in str(caught.value)
    assert "not valid" not in str(caught.value)

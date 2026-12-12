"""Tests for launchd stop and runtime, and the open-file limit in plist_for."""
from __future__ import annotations

import subprocess

from faraday_ops import launchd, units


def _spec(name: str = "nightly") -> units.DaemonSpec:
    return units.DaemonSpec(
        name=name,
        command=("/usr/bin/env", "python", "-m", "faraday_ops"),
        cwd="/tmp",
        enabled=True,
        cadence=units.Cadence(tier="continuous"),
    )


class FakeRunner:
    """Records argv and returns canned CompletedProcess results."""

    def __init__(self, results: list[subprocess.CompletedProcess[str]] | None = None):
        self.calls: list[list[str]] = []
        self._results = results or []
        self._index = 0

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if self._index < len(self._results):
            result = self._results[self._index]
            self._index += 1
            return result
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")


def test_stop_boots_the_agent_out():
    spec = _spec()
    runner = FakeRunner([subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")])
    report = launchd.stop(spec, runner=runner)
    assert report["ok"] is True
    assert len(report["units"]) == 1
    assert report["units"][0]["unit"] == launchd.label(spec)
    assert report["units"][0]["ok"] is True
    assert runner.calls == [["launchctl", "bootout", f"gui/{launchd.os.getuid()}/{launchd.label(spec)}"]]


def test_stopping_an_agent_that_is_not_loaded_is_ok():
    spec = _spec()
    runner = FakeRunner([subprocess.CompletedProcess(args=[], returncode=3, stdout="", stderr="")])
    report = launchd.stop(spec, runner=runner)
    assert report["ok"] is True
    assert report["units"][0]["ok"] is True
    assert "not installed" in report["units"][0]["reason"]


def test_a_failed_bootout_is_reported():
    spec = _spec()
    runner = FakeRunner([subprocess.CompletedProcess(args=[], returncode=5, stdout="", stderr="Boot-out failed")])
    report = launchd.stop(spec, runner=runner)
    assert report["ok"] is False
    assert report["units"][0]["ok"] is False
    assert report["units"][0]["reason"] == "Boot-out failed"


def test_runtime_reads_a_running_agent():
    spec = _spec()
    output = """gui/501/dev.faraday.nightly = {
	active count = 1
	path = /Users/me/Library/LaunchAgents/dev.faraday.nightly.plist
	state = running
	program = /Users/me/faraday/.venv/bin/python
	runs = 1
	pid = 41825
	last exit code = (never exited)
}
"""
    runner = FakeRunner([subprocess.CompletedProcess(args=[], returncode=0, stdout=output, stderr="")])
    rows = launchd.runtime([spec], runner=runner)
    assert len(rows) == 1
    row = rows[0]
    assert row["active"] == "active"
    assert row["pid"] == 41825
    assert row["service_result"] == "success"


def test_runtime_reads_a_stopped_agent_whose_last_run_failed():
    spec = _spec()
    output = """gui/501/dev.faraday.nightly = {
	active count = 0
	state = not running
	pid = 0
	last exit code = 1
}
"""
    runner = FakeRunner([subprocess.CompletedProcess(args=[], returncode=0, stdout=output, stderr="")])
    rows = launchd.runtime([spec], runner=runner)
    assert len(rows) == 1
    row = rows[0]
    assert row["active"] == "inactive"
    assert row["pid"] is None
    assert row["service_result"] == "exit-code"


def test_runtime_of_an_agent_that_is_not_loaded():
    spec = _spec()
    runner = FakeRunner([subprocess.CompletedProcess(args=[], returncode=113, stdout="", stderr="")])
    rows = launchd.runtime([spec], runner=runner)
    assert len(rows) == 1
    row = rows[0]
    assert row["active"] == "inactive"
    assert row["pid"] is None


def test_runtime_rows_have_the_systemd_keys():
    spec = _spec()
    # Get a launchd row.
    runner_launchd = FakeRunner([subprocess.CompletedProcess(args=[], returncode=113, stdout="", stderr="")])
    launchd_rows = launchd.runtime([spec], runner=runner_launchd)
    assert len(launchd_rows) == 1
    launchd_keys = set(launchd_rows[0].keys())

    # Get a systemd row with a fake systemctl runner.
    runner_systemd = FakeRunner([subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")])
    systemd_rows = units.runtime([spec], runner=runner_systemd, cache_s=0)
    assert len(systemd_rows) == 1
    systemd_keys = set(systemd_rows[0].keys())

    assert launchd_keys == systemd_keys


def test_units_stop_and_runtime_use_launchd_on_a_mac(monkeypatch):
    monkeypatch.setattr(units, "_use_launchd", lambda: True)
    spec = _spec()
    runner = FakeRunner([
        subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
        subprocess.CompletedProcess(args=[], returncode=113, stdout="", stderr=""),
    ])
    stop_report = units.stop(spec, runner=runner)
    assert stop_report["ok"] is True
    assert runner.calls[0][0] == "launchctl"

    runtime_rows = units.runtime([spec], runner=runner, cache_s=0)
    assert len(runtime_rows) == 1
    assert runner.calls[1][0] == "launchctl"


def test_every_agent_raises_its_open_file_limit():
    spec = _spec()
    plist = launchd.plist_for(spec)
    assert plist is not None
    assert plist["SoftResourceLimits"] == {"NumberOfFiles": 4096}

def _scheduled_spec() -> units.DaemonSpec:
    return units.DaemonSpec(
        name="daily-refresh",
        command=("/usr/bin/env", "python", "-m", "faraday_ops"),
        cwd="/tmp",
        enabled=True,
        cadence=units.Cadence(tier="daily_light", at="04:00"),
    )


def _print_output(state: str, pid: int, last_exit: str) -> str:
    return (
        "gui/501/dev.faraday.daily-refresh = {\n"
        f"\tstate = {state}\n\tpid = {pid}\n\tlast exit code = {last_exit}\n}}\n"
    )


def test_a_loaded_scheduled_agent_between_runs_reads_as_a_waiting_timer():
    """systemd reports a waiting timer as active/waiting; a loaded scheduled agent must match."""
    output = _print_output("not running", 0, "0")
    runner = FakeRunner([subprocess.CompletedProcess(args=[], returncode=0, stdout=output, stderr="")])
    row = launchd.runtime([_scheduled_spec()], runner=runner)[0]
    assert row["active"] == "active"
    assert row["sub"] == "waiting"
    assert row["service_active"] == "inactive"
    assert row["service_result"] == "success"


def test_a_scheduled_agent_mid_run_reads_as_running():
    output = _print_output("running", 4242, "(never exited)")
    runner = FakeRunner([subprocess.CompletedProcess(args=[], returncode=0, stdout=output, stderr="")])
    row = launchd.runtime([_scheduled_spec()], runner=runner)[0]
    assert row["active"] == "active"
    assert row["sub"] == "running"
    assert row["service_active"] == "active"
    assert row["pid"] == 4242


def test_a_continuous_agent_that_stopped_is_still_inactive():
    output = _print_output("not running", 0, "1")
    runner = FakeRunner([subprocess.CompletedProcess(args=[], returncode=0, stdout=output, stderr="")])
    row = launchd.runtime([_spec()], runner=runner)[0]
    assert row["active"] == "inactive"
    assert row["service_active"] == "inactive"
    assert row["service_result"] == "exit-code"

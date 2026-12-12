"""When the sandbox cannot start, say exactly why and what fixes it, from the context that matters."""
from __future__ import annotations

import subprocess

import pytest

from faraday_ops import bootcheck, doctor
from faraday_ops.workbench import sandbox as sb
from faraday_ops.workbench.errors import WorkbenchError


def _fake_run(returncode=0, stderr="", raises=None):
    def run(argv, **kwargs):
        if raises:
            raise raises
        return subprocess.CompletedProcess(argv, returncode, "", stderr)

    return run


@pytest.fixture(autouse=True)
def _linux_side(monkeypatch):
    """These are about bubblewrap; the macOS sandbox has its own tests."""
    monkeypatch.setattr(sb, "_on_darwin", lambda: False)


def test_a_missing_bubblewrap_says_to_install_it(monkeypatch):
    monkeypatch.setattr(sb.shutil, "which", lambda name: None)
    ok, why = sb.diagnose()
    assert ok is False and "apt install bubblewrap" in why


def test_apparmors_user_namespace_block_is_named_with_its_one_command_fix(monkeypatch):
    monkeypatch.setattr(sb.shutil, "which", lambda name: "/usr/bin/bwrap")
    monkeypatch.setattr(sb.subprocess, "run", _fake_run(1, "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted"))
    ok, why = sb.diagnose()
    assert ok is False
    assert "AppArmor" in why and "tools/fix_sandbox.sh" in why and "apt install" not in why


@pytest.mark.parametrize("stderr", ["bwrap: setting up uid map: Permission denied", "No permissions to create new namespace"])
def test_other_namespace_denials_get_the_same_fix(monkeypatch, stderr):
    monkeypatch.setattr(sb.shutil, "which", lambda name: "/usr/bin/bwrap")
    monkeypatch.setattr(sb.subprocess, "run", _fake_run(1, stderr))
    assert "tools/fix_sandbox.sh" in sb.diagnose()[1]


def test_a_working_bubblewrap_is_ok_and_a_hang_is_reported_plainly(monkeypatch):
    monkeypatch.setattr(sb.shutil, "which", lambda name: "/usr/bin/bwrap")
    monkeypatch.setattr(sb.subprocess, "run", _fake_run(0))
    assert sb.diagnose() == (True, "")
    monkeypatch.setattr(sb.subprocess, "run", _fake_run(raises=subprocess.TimeoutExpired("bwrap", 10)))
    ok, why = sb.diagnose()
    assert ok is False and "10 seconds" in why


def test_the_refusal_a_person_sees_carries_the_real_reason(tmp_path, monkeypatch):
    from faraday_ops.workbench import runtime_controls as runtime_mod
    from faraday_ops.workbench.runtime import AgentRuntime

    monkeypatch.delenv("FARADAY_ALLOW_NO_SANDBOX", raising=False)
    monkeypatch.setattr(runtime_mod.sys, "platform", "linux")
    monkeypatch.setattr(runtime_mod.sandbox_mod, "available", lambda: False)
    monkeypatch.setattr(runtime_mod.sandbox_mod, "diagnose", lambda: (False, "REASON-FROM-DIAGNOSE"))
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.cfg = {}
    with pytest.raises(WorkbenchError) as caught:
        runtime._require_sandbox("build")
    assert "REASON-FROM-DIAGNOSE" in caught.value.message and "bubblewrap" in caught.value.message.lower()


def test_doctor_gives_the_reason_not_a_shrug(monkeypatch):
    monkeypatch.setattr(sb, "available", lambda: False)
    monkeypatch.setattr(sb, "diagnose", lambda: (False, "ONE-COMMAND-FIX"))
    ok, detail = doctor.check_sandbox({})
    assert ok is False and "ONE-COMMAND-FIX" in detail


# -- `faraday ok` tests the sandbox from the services' point of view -----------------
UP = {"faraday-control.service": "active", "faraday-check.timer": "active"}


class Systemctl:
    def __call__(self, argv):
        verb = argv[2]
        if verb == "list-unit-files":
            return subprocess.CompletedProcess(argv, 0, "faraday-control.service enabled enabled\nfaraday-check.service linked enabled\nfaraday-check.timer enabled enabled\n", "")
        if verb == "is-active":
            return subprocess.CompletedProcess(argv, 0, "active\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def _run(tmp_path, sandbox):
    return bootcheck.run(
        {"data_dir": str(tmp_path / "d")}, runner=Systemctl(), sleeper=lambda _s: None,
        ollama=lambda: True, gpu=lambda: True, sandbox=sandbox, state_path=tmp_path / "b.json", wait_s=0,
    )


def test_a_service_context_that_cannot_sandbox_is_a_problem_with_the_fix(tmp_path):
    report = _run(tmp_path, lambda: (False, "blocked. Fix once with: bash tools/fix_sandbox.sh"))
    assert report["ok"] is False and report["sandbox"] is False
    assert any("Build runs" in p and "tools/fix_sandbox.sh" in p for p in report["problems"])


def test_a_working_sandbox_adds_no_problem(tmp_path):
    report = _run(tmp_path, lambda: (True, ""))
    assert report["ok"] is True and report["sandbox"] is True


def test_the_ok_lines_say_whether_builds_can_start(tmp_path):
    for result, word in (((True, ""), "can start"), ((False, "why"), "REFUSED")):
        out = bootcheck.all_good(
            {"data_dir": str(tmp_path / "d")}, runner=Systemctl(), sleeper=lambda _s: None, ollama=lambda: True,
            gpu=lambda: True, sandbox=lambda r=result: r, state_path=tmp_path / "b.json", wait_s=0,
            gpu_minutes_left=60, campaign_running=False,
        )
        assert word in "\n".join(out["lines"])

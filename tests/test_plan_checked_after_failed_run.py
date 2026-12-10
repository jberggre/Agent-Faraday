"""Tests for the rescue path: a failed run whose check passes is committed."""
from __future__ import annotations

import subprocess
from pathlib import Path

from faraday_ops import planrun, plan_gates


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True)
    (repo / "init.txt").write_text("initial\n")
    subprocess.run(["git", "-C", str(repo), "add", "init.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    return repo


def _make_plan(tmp_path: Path) -> Path:
    plan = tmp_path / "plan.md"
    plan.write_text("## A1. First thing\nDo the first.\n")
    return plan


def test_a_failed_run_whose_check_passes_is_committed(tmp_path: Path):
    """Runner exits 1 but check passes: the step is committed and the results line says so."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)

    def fake_runner(prompt, workspace, until=""):
        (repo / "new_file.txt").write_text("content\n")
        return 1

    def fake_check(until, workspace):
        return (0, "ok")

    def fake_gates(workspace, base, task_body):
        return [plan_gates.GateResult(name="red", ok=True, outcome="red", detail="ok")]

    results = planrun.run_plan(plan, repo, runner=fake_runner, check=fake_check, gates=fake_gates, tries=3, until="test")

    assert results[0].status == "ok"
    assert results[0].tries == 1
    assert results[0].commit != ""

    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    assert "the run ended with exit 1 but the check and gates passed" in lines[0]


def test_a_failed_run_whose_check_fails_is_retried(tmp_path: Path):
    """Runner exits 1 and check fails: the step is retried and the retry prompt includes the check output."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)

    prompts: list[str] = []

    def fake_runner(prompt, workspace, until=""):
        prompts.append(prompt)
        return 1

    def fake_check(until, workspace):
        return (1, "boom")

    results = planrun.run_plan(plan, repo, runner=fake_runner, check=fake_check, tries=3, until="test")

    assert results[0].status == "failed"
    assert len(prompts) == 3
    assert "boom" in prompts[1]


def test_a_failed_run_whose_gates_fail_is_not_committed(tmp_path: Path):
    """Runner exits 1, check passes, but gates fail: the step is not committed."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)

    def fake_runner(prompt, workspace, until=""):
        (repo / "new_file.txt").write_text("content\n")
        return 1

    def fake_check(until, workspace):
        return (0, "ok")

    def fake_gates(workspace, base, task_body):
        return [plan_gates.GateResult(name="red", ok=False, outcome="stale-or-hollow", detail="tests pass without change")]

    results = planrun.run_plan(plan, repo, runner=fake_runner, check=fake_check, gates=fake_gates, tries=3, until="test")

    assert results[0].status == "failed"
    assert results[0].commit == ""


def test_exit_2_is_still_a_stop(tmp_path: Path):
    """Runner exits 2: the step is stopped and check is never called."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)

    check_calls: list = []

    def fake_runner(prompt, workspace, until=""):
        return 2

    def fake_check(until, workspace):
        check_calls.append(until)
        return (0, "ok")

    results = planrun.run_plan(plan, repo, runner=fake_runner, check=fake_check, tries=3, until="test")

    assert results[0].status == "stopped"
    assert len(check_calls) == 0


def test_check_runs_once_per_failed_try(tmp_path: Path):
    """Runner exits 1 three times and check fails: check is called exactly 3 times (once per try)."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)

    check_calls: list = []

    def fake_runner(prompt, workspace, until=""):
        return 1

    def fake_check(until, workspace):
        check_calls.append(until)
        return (1, "x")

    results = planrun.run_plan(plan, repo, runner=fake_runner, check=fake_check, tries=3, until="test")

    assert results[0].status == "failed"
    assert len(check_calls) == 3
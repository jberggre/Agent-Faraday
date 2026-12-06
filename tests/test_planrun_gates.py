"""Tests for gates and precheck in planrun."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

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
    plan.write_text("## A1. First thing\nDo the first.\n## A2. Second thing\nDo the second.\n")
    return plan


def test_step_whose_check_already_passes_is_reported_not_run(tmp_path: Path):
    """When precheck returns 0, the step is reported as already passing and the runner is never called."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    
    runner_calls: list = []
    def fake_runner(prompt, workspace, until=""):
        runner_calls.append(prompt)
        return 0
    
    def fake_precheck(until, workspace):
        return 0  # already passes
    
    results = planrun.run_plan(plan, repo, runner=fake_runner, precheck=fake_precheck)
    
    assert len(results) == 2
    assert all(r.status == "ok" for r in results)
    assert all(r.tries == 0 for r in results)
    assert len(runner_calls) == 0  # runner never called
    
    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    assert len(lines) == 2
    assert "already passes, nothing to do" in lines[0]
    assert "already passes, nothing to do" in lines[1]


def test_failed_gate_blocks_commit_and_retries_with_detail(tmp_path: Path):
    """When a gate fails, the try is not committed and the next try's prompt includes gate detail."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    
    call_count = [0]
    prompts: list[str] = []
    
    def fake_runner(prompt, workspace, until=""):
        call_count[0] += 1
        prompts.append(prompt)
        return 0  # runner always succeeds
    
    gate_call_count = [0]
    def fake_gates(workspace, base, task_body):
        gate_call_count[0] += 1
        if gate_call_count[0] <= 2:
            return [plan_gates.GateResult(name="red", ok=False, outcome="stale-or-hollow", detail="tests pass without change")]
        return [plan_gates.GateResult(name="red", ok=True, outcome="red", detail="tests fail on base as expected")]
    
    results = planrun.run_plan(plan, repo, runner=fake_runner, gates=fake_gates, tries=3)
    
    # First task should have taken 3 tries (2 gate failures + 1 success)
    assert results[0].status == "ok"
    assert results[0].tries == 3
    # The prompt for try 2 and 3 should contain gate failure info
    assert len(prompts) >= 2
    # Check that gate detail appears in retry prompts
    found_detail = any("stale-or-hollow" in p for p in prompts[1:])
    assert found_detail


def test_gates_exhausting_tries_fails_the_step(tmp_path: Path):
    """When gates keep failing through all tries, the step is reported as failed."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    
    def fake_runner(prompt, workspace, until=""):
        return 0  # runner always succeeds
    
    def fake_gates(workspace, base, task_body):
        return [plan_gates.GateResult(name="red", ok=False, outcome="stale-or-hollow", detail="always fails")]
    
    results = planrun.run_plan(plan, repo, runner=fake_runner, gates=fake_gates, tries=2)
    
    assert len(results) == 1  # stops after first task fails
    assert results[0].status == "failed"
    
    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    assert "failed after" in lines[0]
    assert "red" in lines[0]


def test_results_line_carries_gate_facts(tmp_path: Path):
    """The ok line includes the gate summary."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    
    def fake_runner(prompt, workspace, until=""):
        return 0
    
    def fake_gates(workspace, base, task_body):
        return [
            plan_gates.GateResult(name="red", ok=True, outcome="red", detail="ok"),
            plan_gates.GateResult(name="integrity", ok=True, outcome="intact", detail="ok"),
        ]
    
    results = planrun.run_plan(plan, repo, runner=fake_runner, gates=fake_gates)
    
    assert results[0].status == "ok"
    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    # The line should contain gate summary
    assert "red ok" in lines[0] or "intact ok" in lines[0]


def test_base_is_recorded_before_the_model_commits(tmp_path: Path):
    """The base sha is captured before the runner runs, so gates see the pre-step state."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    
    recorded_bases: list[str] = []
    
    call_count = [0]
    
    def fake_runner(prompt, workspace, until=""):
        call_count[0] += 1
        # Simulate the runner making a commit on the first call only
        if call_count[0] == 1:
            (repo / "new_file.txt").write_text("new content\n")
            subprocess.run(["git", "-C", str(repo), "add", "new_file.txt"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "runner commit"], check=True)
        return 0
    
    def fake_gates(workspace, base, task_body):
        recorded_bases.append(base)
        return [plan_gates.GateResult(name="red", ok=True, outcome="red", detail="ok")]
    
    planrun.run_plan(plan, repo, runner=fake_runner, gates=fake_gates)
    
    # The base passed to gates should be the sha BEFORE the runner committed
    assert len(recorded_bases) >= 1
    # Verify it's a valid sha (not empty, not the post-commit sha)
    assert recorded_bases[0] != ""
    # The base should be the init commit, not the runner's commit
    init_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD~1"],
        capture_output=True, text=True, check=True
    ).stdout.strip()
    assert recorded_bases[0] == init_sha


def test_cmd_plan_passes_real_gates(monkeypatch: pytest.MonkeyPatch):
    """cmd_plan passes callable gates and precheck to run_plan."""
    from faraday_ops import cli
    
    recorded_kwargs: dict = {}
    
    def _recorder(plan, workspace, **kwargs):
        recorded_kwargs.update(kwargs)
        return [planrun.Result("A1", "T", "ok", 1, "abc", "")]
    
    monkeypatch.setattr(planrun, "run_plan", _recorder)
    args = cli.build_parser().parse_args(["plan", "run", "p.md", "--workspace", "w"])
    code = cli.cmd_plan({}, args)
    
    assert code == 0
    assert callable(recorded_kwargs.get("gates"))
    assert callable(recorded_kwargs.get("precheck"))
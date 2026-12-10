"""Tests for retry note behaviour in planrun."""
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


def test_a_third_try_has_the_retry_note_once(tmp_path: Path):
    """The retry note appears exactly once on the third try, not twice."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    
    prompts: list[str] = []
    def fake_runner(prompt, workspace, until=""):
        prompts.append(prompt)
        return [1, 1, 0][len(prompts) - 1]
    
    planrun.run_plan(plan, repo, runner=fake_runner, tries=3)
    
    assert len(prompts) == 3
    assert prompts[2].count("An earlier try ended") == 1


def test_a_retry_sees_the_check_output(tmp_path: Path):
    """When check returns output, the retry prompt includes it."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    
    prompts: list[str] = []
    def fake_runner(prompt, workspace, until=""):
        prompts.append(prompt)
        return [1, 0][len(prompts) - 1]
    
    def fake_check(until, workspace):
        return (1, "AssertionError: leaked fs-0123.json")
    
    planrun.run_plan(plan, repo, runner=fake_runner, check=fake_check, until="test", tries=2)
    
    assert len(prompts) == 2
    assert "leaked fs-0123.json" in prompts[1]


def test_the_check_output_is_cut_to_its_tail(tmp_path: Path):
    """Only the last 4000 characters of check output appear in the retry prompt."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    
    prompts: list[str] = []
    def fake_runner(prompt, workspace, until=""):
        prompts.append(prompt)
        return [1, 0][len(prompts) - 1]
    
    def fake_check(until, workspace):
        return (1, "§" * 10000 + "TAIL")
    
    planrun.run_plan(plan, repo, runner=fake_runner, check=fake_check, until="test", tries=2)
    
    assert len(prompts) == 2
    assert "TAIL" in prompts[1]
    assert prompts[1].count("§") < 4000


def test_a_retry_sees_the_changed_files(tmp_path: Path):
    """When the runner writes a file, the retry prompt lists it."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    
    prompts: list[str] = []
    call_count = [0]
    def fake_runner(prompt, workspace, until=""):
        call_count[0] += 1
        prompts.append(prompt)
        if call_count[0] == 1:
            pkg_dir = repo / "pkg"
            pkg_dir.mkdir(exist_ok=True)
            (pkg_dir / "added_by_try.py").write_text("# new\n")
            return 1
        return 0
    
    planrun.run_plan(plan, repo, runner=fake_runner, tries=2)
    
    assert len(prompts) == 2
    assert "added_by_try.py" in prompts[1]


def test_gate_failures_appear_once_on_the_third_try(tmp_path: Path):
    """Gate failure details appear exactly once on the third try."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    
    prompts: list[str] = []
    call_count = [0]
    def fake_runner(prompt, workspace, until=""):
        call_count[0] += 1
        prompts.append(prompt)
        return 0
    
    gate_call_count = [0]
    def fake_gates(workspace, base, task_body):
        gate_call_count[0] += 1
        if gate_call_count[0] <= 2:
            return [plan_gates.GateResult(name="lint", ok=False, outcome="lint errors", detail="F401 unused import")]
        return []
    
    planrun.run_plan(plan, repo, runner=fake_runner, gates=fake_gates, tries=3)
    
    assert len(prompts) == 3
    assert prompts[2].count("F401 unused import") == 1
"""Tests for the results line when the model commits during a step.

Defect (measured 2026-12-09): when the model commits itself, run_plan's own
commit call returns "" and the results line said "no changes" although HEAD moved.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from faraday_ops import planrun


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


def _head_short(repo: Path) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
        capture_output=True, text=True, check=True,
    )
    return res.stdout.strip()


def test_a_commit_made_by_the_model_is_reported(tmp_path: Path):
    """The runner writes a file and commits it itself; the line must name that commit."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)

    def runner(prompt: str, workspace: Path, until: str = "") -> int:
        pkg = workspace / "pkg"
        pkg.mkdir(exist_ok=True)
        (pkg / "new.py").write_text("value = 1\n")
        subprocess.run(["git", "-C", str(workspace), "add", "pkg/new.py"], check=True)
        subprocess.run(["git", "-C", str(workspace), "commit", "-q", "-m", "model commit"], check=True)
        return 0

    results = planrun.run_plan(plan, repo, runner=runner)

    assert len(results) == 1
    assert results[0].status == "ok"

    head = _head_short(repo)
    lines = (plan.parent / "PLAN-RESULTS.md").read_text().strip().splitlines()
    assert len(lines) == 1
    assert f"commit {head}" in lines[0]
    assert "committed during the run" in lines[0]
    assert "no changes" not in lines[0]


def test_a_step_that_changes_nothing_says_no_changes(tmp_path: Path):
    """The runner returns 0 and changes nothing; the line must say no changes."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)

    def runner(prompt: str, workspace: Path, until: str = "") -> int:
        return 0

    results = planrun.run_plan(plan, repo, runner=runner)

    assert len(results) == 1
    assert results[0].status == "ok"

    lines = (plan.parent / "PLAN-RESULTS.md").read_text().strip().splitlines()
    assert len(lines) == 1
    assert "no changes" in lines[0]
    assert "commit " not in lines[0]
    assert "committed during the run" not in lines[0]

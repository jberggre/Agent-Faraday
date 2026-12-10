"""Tests for the until_file feature: a step can name a check script outside the workspace."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops import plan_parse, planrun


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


def test_parse_reads_the_until_file_line():
    text = (
        "## A1. First\n"
        "Until-file: /path/to/check.sh\n"
        "do the first\n"
    )
    tasks = plan_parse.parse_plan(text)
    assert len(tasks) == 1
    assert tasks[0].until_file == "/path/to/check.sh"
    assert tasks[0].until == ""


def test_a_step_with_until_and_until_file_is_an_error():
    text = (
        "## A1. First\n"
        "Until: true\n"
        "Until-file: /path/to/check.sh\n"
        "do the first\n"
    )
    with pytest.raises(ValueError, match="A1"):
        plan_parse.parse_plan(text)


def test_the_runner_gets_the_check_as_a_bash_command(tmp_path: Path):
    repo = _init_repo(tmp_path)
    plan = tmp_path / "plan.md"
    check_script = tmp_path / "check.sh"
    check_script.write_text("#!/bin/bash\nexit 0\n")
    plan.write_text(
        "## A1. First\n"
        f"Until-file: {check_script}\n"
        "do the first\n"
    )

    seen_until: list[str] = []
    seen_copy_text: list[str] = []

    def fake_runner(prompt: str, ws: Path, until: str) -> int:
        seen_until.append(until)
        copy_path = ws / ".faraday" / "checks" / "A1.sh"
        if copy_path.exists():
            seen_copy_text.append(copy_path.read_text())
        return 0

    results = planrun.run_plan(plan, repo, runner=fake_runner, commit=lambda *_a: "abc123")

    assert len(results) == 1
    assert results[0].status == "ok"
    assert seen_until == ["bash .faraday/checks/A1.sh"]
    assert seen_copy_text == ["#!/bin/bash\nexit 0\n"]


def test_a_missing_check_file_stops_the_step_before_the_runner(tmp_path: Path):
    repo = _init_repo(tmp_path)
    plan = tmp_path / "plan.md"
    plan.write_text(
        "## A1. First\n"
        "Until-file: /nonexistent/check.sh\n"
        "do the first\n"
    )

    runner_called = False

    def fake_runner(prompt: str, ws: Path, until: str) -> int:
        nonlocal runner_called
        runner_called = True
        return 0

    results = planrun.run_plan(plan, repo, runner=fake_runner, commit=lambda *_a: "abc123")

    assert len(results) == 1
    assert results[0].status == "stopped"
    assert not runner_called
    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    assert "check file not found" in lines[0]


def test_a_run_that_edits_the_check_file_fails_that_try(tmp_path: Path):
    repo = _init_repo(tmp_path)
    plan = tmp_path / "plan.md"
    check_script = tmp_path / "check.sh"
    check_script.write_text("#!/bin/bash\nexit 0\n")
    plan.write_text(
        "## A1. First\n"
        f"Until-file: {check_script}\n"
        "do the first\n"
    )

    def fake_runner(prompt: str, ws: Path, until: str) -> int:
        copy_path = ws / ".faraday" / "checks" / "A1.sh"
        copy_path.write_text("exit 0\n")
        return 0

    results = planrun.run_plan(plan, repo, runner=fake_runner, tries=1, commit=lambda *_a: "abc123")

    assert len(results) == 1
    assert results[0].status == "failed"
    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    assert "check-file" in lines[0]


def test_the_check_copy_is_not_a_change(tmp_path: Path):
    repo = _init_repo(tmp_path)
    plan = tmp_path / "plan.md"
    check_script = tmp_path / "check.sh"
    check_script.write_text("#!/bin/bash\nexit 0\n")
    plan.write_text(
        "## A1. First\n"
        f"Until-file: {check_script}\n"
        "do the first\n"
    )

    def fake_runner(prompt: str, ws: Path, until: str) -> int:
        return 0

    results = planrun.run_plan(plan, repo, runner=fake_runner, commit=lambda *_a: "abc123")

    assert len(results) == 1
    assert results[0].status == "ok"
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert ".faraday" not in status.stdout

def test_the_try_after_an_edited_check_gets_a_fresh_copy(tmp_path: Path):
    """A retry must run the real check again, not the copy the last try edited."""
    repo = _init_repo(tmp_path)
    plan = tmp_path / "plan.md"
    check_script = tmp_path / "check.sh"
    check_script.write_text("#!/bin/bash\nexit 0\n")
    plan.write_text(f"## A1. First\nUntil-file: {check_script}\ndo the first\n")
    seen: list[str] = []

    def fake_runner(prompt: str, ws: Path, until: str) -> int:
        copy_path = ws / ".faraday" / "checks" / "A1.sh"
        seen.append(copy_path.read_text())
        if len(seen) == 1:
            copy_path.write_text("exit 0\n")
        return 0

    results = planrun.run_plan(plan, repo, runner=fake_runner, tries=2, commit=lambda *_a: "abc123")

    assert seen == ["#!/bin/bash\nexit 0\n", "#!/bin/bash\nexit 0\n"]
    assert results[0].status == "ok"


def test_the_precheck_finds_the_check_copy_with_worktrees(tmp_path: Path):
    repo = _init_repo(tmp_path)
    plan = tmp_path / "plan.md"
    check_script = tmp_path / "check.sh"
    check_script.write_text("exit 1\n")
    plan.write_text(f"## A1. First\nUntil-file: {check_script}\ndo the first\n")
    (tmp_path / "data").mkdir()
    cfg = {"paths": {"data_dir": str(tmp_path / "data")}, "plan": {"worker_mode": "autopilot", "autopilot_hourly_cap": 20}}
    found: list[bool] = []

    def precheck(until: str, folder: Path) -> int:
        found.append((folder / ".faraday" / "checks" / "A1.sh").is_file())
        return 1

    planrun.run_plan(
        plan, repo, runner=lambda *_a: 1, tries=1, precheck=precheck,
        use_worktrees=True, worktrees_root=tmp_path / "workers", cfg=cfg,
    )

    assert found == [True]

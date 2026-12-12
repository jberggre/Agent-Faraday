"""Tests for undoing commits the model makes during a step (plan task H1).

Defect (measured 2026-12-10): in round 6, step K1's first try ran `git commit`
itself before any check or gate had run. run_plan left that commit on the branch,
so every later step started from a tree that failed lint.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from faraday_ops import plan_retry, planrun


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


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )
    return res.stdout.strip()


def _model_commit_runner(prompts: list[str] | None = None, code: int = 1):
    """A runner that writes pkg/new.py, commits it itself, and returns `code`."""

    def runner(prompt: str, workspace: Path, until: str = "") -> int:
        if prompts is not None:
            prompts.append(prompt)
        pkg = workspace / "pkg"
        pkg.mkdir(exist_ok=True)
        (pkg / "new.py").write_text("value = 1\n")
        subprocess.run(["git", "-C", str(workspace), "add", "pkg/new.py"], check=True)
        subprocess.run(["git", "-C", str(workspace), "commit", "-q", "-m", "model commit"], check=True)
        return code

    return runner


def test_a_failed_step_leaves_no_model_commit(tmp_path: Path):
    """The runner commits on every try; after the step fails, HEAD is back at base."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    results = planrun.run_plan(plan, repo, runner=_model_commit_runner(), tries=3)

    assert len(results) == 1
    assert results[0].status == "failed"
    assert _git(repo, "rev-parse", "HEAD") == base
    # The failed step's edits are set aside in a stash, not left in the workspace.
    assert not (repo / "pkg" / "new.py").is_file()
    stash_list = _git(repo, "stash", "list")
    assert "A1" in stash_list


def test_a_passing_step_commits_under_the_step_title(tmp_path: Path):
    """The runner commits itself; the step's own commit carries the step title."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")

    results = planrun.run_plan(plan, repo, runner=_model_commit_runner(code=0))

    assert len(results) == 1
    assert results[0].status == "ok"
    assert _git(repo, "rev-list", "--count", f"{base}..HEAD") == "1"
    assert _git(repo, "log", "-1", "--format=%s") == "First thing"


def test_the_gates_see_the_models_commit_as_changes(tmp_path: Path):
    """At gate time HEAD is base again and the model's file is staged."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")
    seen: list[tuple[str, str]] = []

    def gates(workspace: Path, base_arg: str, task_body: str) -> list:
        seen.append((_git(workspace, "rev-parse", "HEAD"), _git(workspace, "diff", "--cached", "--name-only")))
        return []

    planrun.run_plan(plan, repo, runner=_model_commit_runner(code=0), gates=gates)

    assert seen == [(base, "pkg/new.py")]


def test_a_retry_is_told_about_committed_files(tmp_path: Path):
    """After a self-commit the retry prompt names the committed file."""
    repo = _init_repo(tmp_path)
    plan = _make_plan(tmp_path)
    prompts: list[str] = []

    results = planrun.run_plan(plan, repo, runner=_model_commit_runner(prompts=prompts), tries=2)

    assert len(results) == 1
    assert len(prompts) == 2
    assert "pkg/new.py" in prompts[1]


def test_undo_commits_does_nothing_without_a_move(tmp_path: Path):
    """undo_commits returns "" and leaves HEAD alone when HEAD is already base."""
    repo = _init_repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")

    assert plan_retry.undo_commits(repo, head) == ""
    assert _git(repo, "rev-parse", "HEAD") == head
"""Tests for commit scoping and failed-step stash in planrun.

Two defects fixed here:
1. git_commit staged only the step's paths but then ran `git commit` with no
   pathspec, sweeping any pre-staged files into the commit.
2. A failed step left its edits in the workspace, contaminating the next step.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops import planrun, plan_workers


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """Create a throwaway git repo with one initial commit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    # Make one commit so HEAD exists.
    (repo / "init.txt").write_text("init\n", encoding="utf-8")
    _git(repo, "add", "init.txt")
    _git(repo, "commit", "-m", "init")
    return repo


# ---------------------------------------------------------------------------
# git_commit scoping
# ---------------------------------------------------------------------------


def test_commit_leaves_earlier_staged_files_out(repo: Path):
    """A file staged before the step must NOT appear in the step's commit."""
    # Pre-stage b.txt so it is in the baseline.
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "add", "b.txt")
    baseline = plan_workers.snapshot_dirty_paths(repo)
    assert baseline is not None
    assert "b.txt" in baseline

    # The step changes c.txt.
    (repo / "c.txt").write_text("c\n", encoding="utf-8")

    sha = planrun.git_commit(repo, "Step", baseline_status=baseline)
    assert sha  # got a commit

    # The commit should contain only c.txt.
    names = _git(repo, "show", "--name-only", "--format=", "HEAD").stdout.strip().splitlines()
    assert names == ["c.txt"]

    # b.txt should still be staged (not committed).
    staged = _git(repo, "diff", "--cached", "--name-only").stdout.strip().splitlines()
    assert "b.txt" in staged


def test_commit_takes_new_and_deleted_files(repo: Path):
    """A step that creates and deletes files commits both."""
    # Create a tracked file to delete.
    (repo / "old.txt").write_text("old\n", encoding="utf-8")
    _git(repo, "add", "old.txt")
    _git(repo, "commit", "-m", "add old")

    baseline = plan_workers.snapshot_dirty_paths(repo)
    assert baseline is not None

    # The step creates new.txt and deletes old.txt.
    (repo / "new.txt").write_text("new\n", encoding="utf-8")
    (repo / "old.txt").unlink()

    sha = planrun.git_commit(repo, "Step", baseline_status=baseline)
    assert sha

    name_status = _git(repo, "show", "--name-status", "--format=", "HEAD").stdout.strip()
    assert "A\tnew.txt" in name_status
    assert "D\told.txt" in name_status


def test_commit_with_nothing_touched_returns_empty(repo: Path):
    """When nothing changed since the baseline, git_commit returns ''."""
    baseline = plan_workers.snapshot_dirty_paths(repo)
    assert baseline is not None

    sha = planrun.git_commit(repo, "Step", baseline_status=baseline)
    assert sha == ""


# ---------------------------------------------------------------------------
# Failed-step stash
# ---------------------------------------------------------------------------


def test_a_failed_step_is_set_aside(repo: Path):
    """A failed step's edits are stashed, not left in the workspace."""
    # The owner's own change before the run.
    (repo / "y.txt").write_text("owner change\n", encoding="utf-8")

    plan_file = repo / "plan.md"
    plan_file.write_text("## A1. Do a thing\n", encoding="utf-8")

    def runner(prompt: str, workspace: Path, until: str) -> int:
        (workspace / "x.txt").write_text("step work\n", encoding="utf-8")
        return 1  # Fail so the check is called

    def check(until: str, workspace: Path) -> tuple[int, str]:
        return (1, "no")

    planrun.run_plan(
        plan_file,
        repo,
        tries=2,
        runner=runner,
        check=check,
    )

    # x.txt should not exist (stashed away).
    assert not (repo / "x.txt").exists()

    # y.txt should still have the owner's change.
    assert (repo / "y.txt").read_text(encoding="utf-8") == "owner change\n"

    # Exactly one stash entry, containing A1.
    stash_list = _git(repo, "stash", "list").stdout.strip()
    assert stash_list
    assert "A1" in stash_list

    # The results line mentions "set aside".
    results_text = (repo / "PLAN-RESULTS.md").read_text(encoding="utf-8")
    assert "set aside" in results_text


def test_a_failed_step_with_no_edits_stashes_nothing(repo: Path):
    """A failed step that wrote nothing does not create a stash."""
    plan_file = repo / "plan.md"
    plan_file.write_text("## A1. Do a thing\n", encoding="utf-8")

    def runner(prompt: str, workspace: Path, until: str) -> int:
        return 0  # writes nothing

    def check(until: str, workspace: Path) -> tuple[int, str]:
        return (1, "no")

    planrun.run_plan(
        plan_file,
        repo,
        tries=2,
        runner=runner,
        check=check,
    )

    # No stash entries.
    stash_list = _git(repo, "stash", "list").stdout.strip()
    assert stash_list == ""

    # The results line does NOT contain "set aside".
    results_text = (repo / "PLAN-RESULTS.md").read_text(encoding="utf-8")
    assert "set aside" not in results_text
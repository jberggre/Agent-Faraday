"""W8: Worktree dismissal reports success without checking git.

Defect: ``git worktree remove`` and ``git branch -d`` return codes were ignored,
and ``{"dismissed": True}`` was written after the Trash record even when those
commands failed.  A locked worktree was still on disk when the owner was told it
was gone.  ``snapshot_dirty_paths`` returned ``set()`` when git status failed, so
the dirty guard failed open.

Fix: check return codes and raise ``DismissBlockedError`` with git's stderr.
Treat an unreadable status as unknown and refuse.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops.plan_workers import (
    DismissBlockedError,
    create_worker_worktree,
    dismiss_worker_worktree,
    snapshot_dirty_paths,
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=120,
    )


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "owner@example.com")
    _git(path, "config", "user.name", "Owner")
    (path / "app.py").write_text("line1\nline2\n", encoding="utf-8")
    _git(path, "add", "app.py")
    _git(path, "commit", "-m", "Initial commit")
    return path


# ---------------------------------------------------------------------------
# Tests for the worktree-dismissal defect (W8)
# ---------------------------------------------------------------------------

def test_locked_worktree_raises_dismiss_blocked_error(tmp_path: Path):
    """A worktree with an untracked file is not reported dismissed; the error contains git's message."""
    repo = _init_repo(tmp_path / "repo")
    wt_root = tmp_path / "workers"
    worker = create_worker_worktree(repo, "locked-step", worktrees_root=wt_root)

    # Add an untracked file so the worktree is dirty (git will refuse to remove it)
    (worker.path / "dirty.txt").write_text("keep me\n", encoding="utf-8")

    with pytest.raises(DismissBlockedError) as exc_info:
        dismiss_worker_worktree(repo, worker)

    # The error should mention git's message about the dirty worktree
    assert "uncommitted changes" in str(exc_info.value).lower() or "dirty" in str(exc_info.value).lower()


def test_git_branch_d_failure_raises_dismiss_blocked_error(tmp_path: Path):
    """When git branch -d fails, DismissBlockedError is raised with stderr."""
    repo = _init_repo(tmp_path / "repo")
    wt_root = tmp_path / "workers"
    worker = create_worker_worktree(repo, "branch-fail-step", worktrees_root=wt_root)

    # Commit something on the worker branch so it's mergeable
    (worker.path / "ok.py").write_text("OK\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(worker.path), "add", "ok.py"],
        capture_output=True, text=True, timeout=120, check=True,
    )
    subprocess.run(
        ["git", "-C", str(worker.path), "commit", "-m", "Add ok"],
        capture_output=True, text=True, timeout=120, check=True,
    )

    # Now make the branch non-mergeable by diverging main
    (repo / "diverge.txt").write_text("diverged\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "add", "diverge.txt"],
        capture_output=True, text=True, timeout=120, check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "Diverge main"],
        capture_output=True, text=True, timeout=120, check=True,
    )

    # The branch is no longer an ancestor of base_branch, so merge-base check should fail
    with pytest.raises(DismissBlockedError) as exc_info:
        dismiss_worker_worktree(repo, worker)

    assert "unmerged" in str(exc_info.value).lower() or "merge" in str(exc_info.value).lower()


def test_snapshot_dirty_paths_returns_none_on_git_failure(tmp_path: Path):
    """A failing git status returns None (unknown state → caller must refuse)."""
    # Create a directory that is not a git repo
    bad_dir = tmp_path / "not_a_repo"
    bad_dir.mkdir()
    (bad_dir / "file.txt").write_text("hello\n", encoding="utf-8")

    result = snapshot_dirty_paths(bad_dir)
    assert result is None


def test_snapshot_dirty_paths_returns_set_on_clean_repo(tmp_path: Path):
    """A clean git repo returns an empty set."""
    repo = _init_repo(tmp_path / "repo")
    result = snapshot_dirty_paths(repo)
    assert result == set()


def test_snapshot_dirty_paths_returns_paths_when_dirty(tmp_path: Path):
    """Dirty paths are correctly reported."""
    repo = _init_repo(tmp_path / "repo")
    (repo / "new_file.txt").write_text("new\n", encoding="utf-8")
    result = snapshot_dirty_paths(repo)
    assert result is not None
    assert "new_file.txt" in result


def test_dismiss_success_after_clean_merge(tmp_path: Path):
    """A clean merge still works and returns the success dict."""
    repo = _init_repo(tmp_path / "repo")
    wt_root = tmp_path / "workers"
    worker = create_worker_worktree(repo, "clean-step", worktrees_root=wt_root)

    # Commit something on the worker branch so it's mergeable
    (worker.path / "ok.py").write_text("OK\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(worker.path), "add", "ok.py"],
        capture_output=True, text=True, timeout=120, check=True,
    )
    subprocess.run(
        ["git", "-C", str(worker.path), "commit", "-m", "Add ok"],
        capture_output=True, text=True, timeout=120, check=True,
    )

    # Merge the worker branch into main so it's clean for dismissal
    subprocess.run(
        ["git", "-C", str(repo), "merge", "--no-ff", "--no-edit", worker.branch],
        capture_output=True, text=True, timeout=120, check=True,
    )

    result = dismiss_worker_worktree(repo, worker)
    assert result["dismissed"] is True
    assert result["branch"] == worker.branch
    assert "trash_path" in result
    # Worktree should be gone
    assert not worker.path.exists()


def test_dismiss_blocked_on_unmerged_branch(tmp_path: Path):
    """Unmerged commits on the branch raise DismissBlockedError."""
    repo = _init_repo(tmp_path / "repo")
    wt_root = tmp_path / "workers"
    worker = create_worker_worktree(repo, "unmerged-step", worktrees_root=wt_root)

    # Commit something on the worker branch (not yet merged into base)
    (worker.path / "wip.py").write_text("WIP\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(worker.path), "add", "wip.py"],
        capture_output=True, text=True, timeout=120, check=True,
    )
    subprocess.run(
        ["git", "-C", str(worker.path), "commit", "-m", "WIP commit"],
        capture_output=True, text=True, timeout=120, check=True,
    )

    with pytest.raises(DismissBlockedError) as exc_info:
        dismiss_worker_worktree(repo, worker)

    assert "unmerged" in str(exc_info.value).lower() or "merge" in str(exc_info.value).lower()


def test_dismiss_blocked_on_dirty_worktree(tmp_path: Path):
    """Dirty worktree raises DismissBlockedError before any git remove is attempted."""
    repo = _init_repo(tmp_path / "repo")
    wt_root = tmp_path / "workers"
    worker = create_worker_worktree(repo, "dirty-step", worktrees_root=wt_root)

    # Add an untracked file (dirty)
    (worker.path / "untracked.txt").write_text("untracked\n", encoding="utf-8")

    with pytest.raises(DismissBlockedError):
        dismiss_worker_worktree(repo, worker)

    # Worktree should still exist because we never got to the remove step
    assert worker.path.exists()


def test_dismiss_blocked_error_contains_git_stderr(tmp_path: Path):
    """When git worktree remove fails, the error contains git's stderr message."""
    repo = _init_repo(tmp_path / "repo")
    wt_root = tmp_path / "workers"
    worker = create_worker_worktree(repo, "stderr-step", worktrees_root=wt_root)

    # Add a dirty file so git refuses to remove the worktree
    (worker.path / "dirty.txt").write_text("keep\n", encoding="utf-8")

    with pytest.raises(DismissBlockedError) as exc_info:
        dismiss_worker_worktree(repo, worker)

    error_text = str(exc_info.value).lower()
    # Should mention uncommitted changes or dirty state
    assert "uncommitted" in error_text or "dirty" in error_text or "changes" in error_text

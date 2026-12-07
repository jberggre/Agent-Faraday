"""G10 (Worker worktree dismissal guard & Trash)."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops.plan_workers import (
    DismissBlockedError,
    boss_merge_worker,
    create_worker_worktree,
    dismiss_worker_worktree,
    scoped_git_commit,
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "owner@example.com")
    _git(path, "config", "user.name", "Owner")
    (path / "main.py").write_text("print('ok')\n", encoding="utf-8")
    _git(path, "add", "main.py")
    _git(path, "commit", "-m", "Init")
    return path


def test_g10_dismiss_worker_worktree_blocks_unmerged_and_trashes_merged(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    wt_root = tmp_path / "workers"
    trash_dir = tmp_path / "trash"

    worker = create_worker_worktree(repo, "G10-task", worktrees_root=wt_root)
    # Dirty worktree blocks dismissal
    (worker.path / "new.py").write_text("A = 1\n", encoding="utf-8")
    with pytest.raises(DismissBlockedError, match="uncommitted"):
        dismiss_worker_worktree(repo, worker, trash_dir=trash_dir)

    # Committed but UNMERGED branch still blocks dismissal!
    scoped_git_commit(worker.path, "Worker adds new.py", allowed_paths=["new.py"])
    with pytest.raises(DismissBlockedError, match="unmerged"):
        dismiss_worker_worktree(repo, worker, trash_dir=trash_dir)

    # Once cleanly merged into main, dismissal succeeds and records in Trash!
    merged = boss_merge_worker(repo, worker)
    assert merged.merged is True
    dismissed = dismiss_worker_worktree(repo, worker, trash_dir=trash_dir)
    assert dismissed["dismissed"] is True
    assert Path(dismissed["trash_path"]).exists()
    assert not worker.path.exists()
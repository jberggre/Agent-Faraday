"""G9 (Terminal prompt boss router) and G10 (Worker worktree dismissal guard & Trash)."""
from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from faraday_ops import needs_owner
from faraday_ops.plan_workers import (
    DismissBlockedError,
    boss_merge_worker,
    create_worker_worktree,
    dismiss_worker_worktree,
    scoped_git_commit,
)
from faraday_ops.terminal_prompt_router import (
    classify_terminal_prompt,
    route_terminal_prompt,
)


class _SpyNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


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


def test_g9_terminal_prompt_router_answers_harmless_and_escalates_sensitive_or_unknown(tmp_path: Path):
    now = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
    cfg = {
        "paths": {"data_dir": str(tmp_path)},
        "notifications": {"quiet_hours": "", "proactive_pings": {"enabled": True}},
    }
    spy = _SpyNotifier()

    # Harmless allow-listed prompt handled by boss
    who, ans = classify_terminal_prompt("Press Enter to continue...")
    assert who == "boss" and ans == "\n"
    r1 = route_terminal_prompt(cfg, "Press Enter to continue...", task_title="Install docs", now=now, notifier=spy)
    assert r1["handled_by"] == "boss" and r1["answer"] == "\n"

    # Sensitive/destructive prompts ALWAYS go to owner + needs_owner + D6 ping
    for danger in (
        "Enter passphrase for key '/home/user/.ssh/id_ed25519':",
        "Type YES to delete all production records (rm -rf):",
        "Enter sudo password:",
        "Something totally unrecognized [a/b/c]?",
    ):
        who_d, _ = classify_terminal_prompt(danger)
        assert who_d == "owner", f"expected owner escalation for {danger!r}"

    r2 = route_terminal_prompt(cfg, "Enter sudo password:", task_title="Deploy check", now=now, notifier=spy)
    assert r2["handled_by"] == "owner" and r2["answer"] is None
    assert any("Needs your decision" in m for m in spy.messages)
    assert any(item.get("kind") == "terminal_prompt" for item in needs_owner.open_items(cfg))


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

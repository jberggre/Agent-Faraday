"""`/diff`: reviewing the worktree from the console, and what it refuses.

The module is exercised against a real throwaway repository, because the thing
under test is what git prints, not a rendering of it.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops import diffview, repl
from faraday_ops.tui.completion import COMMANDS, complete_value

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "note.txt").write_text("one\n", encoding="utf-8")
    _git(root, "add", "note.txt")
    _git(root, "commit", "-qm", "seed")
    return root


def test_an_unstaged_edit_is_shown_and_counted(repo: Path) -> None:
    (repo / "note.txt").write_text("two\n", encoding="utf-8")
    result = diffview.review(repo)
    assert result["ok"] is True
    assert "unstaged: 1 file, +1 -1" in result["output"]
    assert "-one" in result["output"]
    assert "+two" in result["output"]
    assert "untracked" not in result["output"]


def test_a_staged_edit_is_only_shown_when_asked_for(repo: Path) -> None:
    (repo / "note.txt").write_text("two\n", encoding="utf-8")
    _git(repo, "add", "note.txt")

    unstaged = diffview.review(repo)
    assert unstaged["output"] == "no unstaged changes"

    staged = diffview.review(repo, staged=True)
    assert staged["ok"] is True
    assert "staged: 1 file, +1 -1" in staged["output"]
    assert "+two" in staged["output"]


def test_stat_is_a_summary_not_a_patch(repo: Path) -> None:
    (repo / "note.txt").write_text("two\n", encoding="utf-8")
    result = diffview.review(repo, stat=True)
    assert "note.txt" in result["output"]
    assert "@@" not in result["output"]


def test_a_path_narrows_the_review(repo: Path) -> None:
    (repo / "note.txt").write_text("two\n", encoding="utf-8")
    (repo / "other.txt").write_text("kept\n", encoding="utf-8")
    _git(repo, "add", "other.txt")
    _git(repo, "commit", "-qm", "other")
    (repo / "other.txt").write_text("changed\n", encoding="utf-8")

    narrowed = diffview.review(repo, path="note.txt")
    assert "note.txt" in narrowed["output"]
    assert "other.txt" not in narrowed["output"]
    assert narrowed["files"] == 1


def test_untracked_files_are_named_rather_than_silently_omitted(repo: Path) -> None:
    (repo / "fresh.txt").write_text("new\n", encoding="utf-8")
    result = diffview.review(repo)
    assert "no unstaged changes" in result["output"]
    assert "note: 1 untracked file not in this diff" in result["output"]


def test_a_directory_that_is_not_a_work_tree_is_refused(tmp_path: Path) -> None:
    result = diffview.review(tmp_path)
    assert result["ok"] is False
    assert "not a git work tree" in result["output"]
    assert diffview.review(tmp_path / "missing")["output"].startswith("no such directory")


def test_a_missing_path_is_refused(repo: Path) -> None:
    result = diffview.review(repo, path="nowhere.txt")
    assert result["ok"] is False
    assert result["output"] == "no such path: nowhere.txt"


def test_a_long_diff_is_bounded(repo: Path) -> None:
    (repo / "note.txt").write_text("".join(f"line {n}\n" for n in range(200)), encoding="utf-8")
    result = diffview.review(repo, limit=200)
    assert result["ok"] is True
    assert result["truncated"] is True
    assert "diff truncated at 200 characters" in result["output"]
    assert len(result["output"]) < 1000


def test_the_command_passes_its_flags_and_takes_no_approval(monkeypatch, repo: Path) -> None:
    seen: dict = {}

    def fake_review(cwd, **kwargs):
        seen["cwd"] = cwd
        seen.update(kwargs)
        return {"ok": True, "output": "the review"}

    monkeypatch.setattr(diffview, "review", fake_review)
    state = repl.ReplState(cfg=CFG, session=repl.session_mod.Session(perms="manual"), cwd=str(repo))
    result = repl.handle(state, "/diff --staged --stat note.txt")
    assert result["ok"] is True
    assert result["output"] == "the review"
    assert result.get("policy") is None
    assert seen == {
        "cwd": str(repo),
        "staged": True,
        "stat": True,
        "path": "note.txt",
    }

    bad = repl.handle(state, "/diff --bogus")
    assert bad["ok"] is False
    assert bad["output"] == diffview.USAGE


def test_the_command_is_documented_and_completable_from_the_help_text() -> None:
    assert "/diff" in COMMANDS
    assert complete_value("/di") == "/diff"

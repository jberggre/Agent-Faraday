"""Test for wo_5 — commit_scoped scoped commits and SHA reporting.

Defect. Probe: with one unrelated file pre-staged, commit_scoped(paths=["wanted.py"])
committed ['unrelated.py', 'wanted.py'] and returned {'commit': '[main 2'}. The real
id was 27215d1. The git add return code is ignored, so a gitignored path fails later
with "nothing to commit" surfaced as an HTTP 500.

Fix. git commit -m <msg> -- <paths>; check both return codes; read the id from
git rev-parse --short HEAD. Reject pathspec magic (:), absolute paths and ...

Test. A repo with a pre-staged unrelated file commits only the requested path; the
returned id is seven hex characters matching HEAD.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest

from faraday_ops.workbench.branch_panel import commit_scoped


# ── helpers ──────────────────────────────────────────────────────────────────

def _make_repo() -> Path:
    """Create a minimal git repo with one commit on main."""
    d = Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-b", "main"], cwd=d, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=d, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=d, check=True, capture_output=True)
    (d / "README.md").write_text("hello\n")
    subprocess.run(["git", "add", "README.md"], cwd=d, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=d, check=True, capture_output=True)
    return d


def _head_sha(repo: Path) -> str:
    """Return the full 40-char HEAD commit SHA."""
    out = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    )
    return out.stdout.strip()


def _head_short(repo: Path) -> str:
    """Return the short (7-char) HEAD commit SHA."""
    out = subprocess.run(
        ["git", "rev-parse", "--short=7", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    )
    return out.stdout.strip()


def _index_files(repo: Path) -> list[str]:
    """Return the list of files currently staged in the index."""
    out = subprocess.run(
        ["git", "diff", "--cached", "--name-only"], cwd=repo, capture_output=True, text=True, check=True
    )
    return [f for f in out.stdout.strip().splitlines() if f]


# ── commit_scoped unit / integration tests ───────────────────────────────────

class TestCommitScoped:
    # ── scoped commit (the core defect) ────────────────────────────────

    def test_commits_only_requested_path(self):
        """With one unrelated file pre-staged, only the requested path is committed."""
        repo = _make_repo()
        # Pre-stage an unrelated file
        (repo / "unrelated.py").write_text("unrelated\n")
        subprocess.run(["git", "add", "unrelated.py"], cwd=repo, check=True, capture_output=True)

        # Create the wanted file (unstaged)
        (repo / "wanted.py").write_text("wanted\n")

        result: dict[str, Any] = commit_scoped(repo, "add wanted", paths=["wanted.py"])

        assert result["ok"] is True
        # Verify only wanted.py appears in the commit (unrelated.py stays staged but not committed)
        out = subprocess.run(
            ["git", "show", "--name-only", "--format=", "HEAD"],
            cwd=repo, capture_output=True, text=True, check=True
        )
        committed_files = [f for f in out.stdout.strip().splitlines() if f]
        assert committed_files == ["wanted.py"]

    def test_scoped_sha_matches_head(self):
        """The returned id is seven hex characters matching HEAD."""
        repo = _make_repo()
        (repo / "file.txt").write_text("content\n")
        result: dict[str, Any] = commit_scoped(repo, "add file", paths=["file.txt"])

        short = result["commit"]
        assert re.fullmatch(r"[0-9a-f]{7}", short) is not None
        assert short == _head_short(repo)

    def test_pre_staged_file_not_included(self):
        """A pre-staged file that was NOT in paths must not appear in the commit."""
        repo = _make_repo()
        # Pre-stage two files
        (repo / "a.py").write_text("a\n")
        (repo / "b.py").write_text("b\n")
        subprocess.run(["git", "add", "a.py", "b.py"], cwd=repo, check=True, capture_output=True)

        # Commit only a.py
        result: dict[str, Any] = commit_scoped(repo, "only a", paths=["a.py"])

        assert result["ok"] is True
        out = subprocess.run(
            ["git", "show", "--name-only", "--format=", "HEAD"],
            cwd=repo, capture_output=True, text=True, check=True
        )
        committed_files = [f for f in out.stdout.strip().splitlines() if f]
        assert committed_files == ["a.py"]

    # ── validation tests ───────────────────────────────────────────────

    def test_empty_paths_raises(self):
        with pytest.raises(ValueError, match="paths must be non-empty"):
            commit_scoped(_make_repo(), "msg", paths=[])

    def test_empty_message_raises(self):
        repo = _make_repo()
        (repo / "x.py").write_text("x\n")
        with pytest.raises(ValueError, match="message must be non-empty"):
            commit_scoped(repo, "", paths=["x.py"])

    def test_whitespace_only_message_raises(self):
        repo = _make_repo()
        (repo / "x.py").write_text("x\n")
        with pytest.raises(ValueError, match="message must be non-empty"):
            commit_scoped(repo, "   ", paths=["x.py"])

    def test_absolute_path_rejected(self):
        repo = _make_repo()
        (repo / "x.py").write_text("x\n")
        with pytest.raises(ValueError, match="absolute paths are not allowed"):
            commit_scoped(repo, "msg", paths=["/etc/passwd"])

    def test_pathspec_magic_rejected(self):
        repo = _make_repo()
        (repo / "x.py").write_text("x\n")
        with pytest.raises(ValueError, match="glob patterns are not allowed"):
            commit_scoped(repo, "msg", paths=["*.py"])

    def test_pathspec_magic_rejected_globstar(self):
        repo = _make_repo()
        (repo / "x.py").write_text("x\n")
        with pytest.raises(ValueError, match="glob patterns are not allowed"):
            commit_scoped(repo, "msg", paths=["**/*.py"])

    def test_ellipsis_rejected(self):
        repo = _make_repo()
        (repo / "a.py").write_text("a\n")
        (repo / "b.py").write_text("b\n")
        with pytest.raises(ValueError, match="pathspec ellipsis is not allowed"):
            commit_scoped(repo, "msg", paths=["a.py", "...", "b.py"])

    # ── multiple paths ─────────────────────────────────────────────────

    def test_multiple_paths_committed_together(self):
        """Multiple requested paths are all committed in one commit."""
        repo = _make_repo()
        (repo / "x.py").write_text("x\n")
        (repo / "y.py").write_text("y\n")
        result: dict[str, Any] = commit_scoped(repo, "add x and y", paths=["x.py", "y.py"])

        assert result["ok"] is True
        out = subprocess.run(
            ["git", "show", "--name-only", "--format=", "HEAD"],
            cwd=repo, capture_output=True, text=True, check=True
        )
        committed_files = sorted(f for f in out.stdout.strip().splitlines() if f)
        assert committed_files == ["x.py", "y.py"]

    def test_multiple_paths_sha_matches_head(self):
        """The returned id matches HEAD after a multi-path commit."""
        repo = _make_repo()
        (repo / "x.py").write_text("x\n")
        result: dict[str, Any] = commit_scoped(repo, "add x", paths=["x.py"])
        assert result["commit"] == _head_short(repo)

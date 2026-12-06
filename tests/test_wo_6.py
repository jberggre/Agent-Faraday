"""Test for wo_6 — scoped_git_commit leaks pre-staged files into the commit.

Defect. scoped_git_commit has the same shape as #5: it calls ``git commit -m <msg>``
without passing ``-- <paths>``, so everything in the index is committed, not just
the paths we asked for.  The existing test suite only uses untracked files, so the
leak goes undetected.

Fix. Pass ``-- <staged_paths>`` to ``git commit`` so only the requested paths are
included; pre-staged unrelated files stay in the index but are not committed.

Test. Pre-stage an unrelated file and assert it is absent from the commit.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

from faraday_ops.plan_workers import scoped_git_commit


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


def _head_short(repo: Path) -> str:
    """Return the short (7-char) HEAD commit SHA."""
    out = subprocess.run(
        ["git", "rev-parse", "--short=7", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    )
    return out.stdout.strip()


def _committed_files(repo: Path) -> list[str]:
    """Return the list of files in the current HEAD commit."""
    out = subprocess.run(
        ["git", "show", "--name-only", "--format=", "HEAD"],
        cwd=repo, capture_output=True, text=True, check=True
    )
    return [f for f in out.stdout.strip().splitlines() if f]


# ── scoped_git_commit tests ─────────────────────────────────────────────────

class TestScopedGitCommit:

    def test_pre_staged_unrelated_file_not_in_commit(self):
        """Pre-stage an unrelated file and assert it is absent from the commit."""
        repo = _make_repo()

        # Pre-stage an unrelated file (this is the defect trigger).
        (repo / "unrelated.py").write_text("unrelated\n")
        subprocess.run(["git", "add", "unrelated.py"], cwd=repo, check=True, capture_output=True)

        # Create a new file and commit only it.
        (repo / "wanted.py").write_text("wanted\n")
        sha = scoped_git_commit(repo, "add wanted", allowed_paths=["wanted.py"])

        assert sha != ""
        assert re.fullmatch(r"[0-9a-f]{7}", sha) is not None

        # The commit should contain only wanted.py.
        committed = _committed_files(repo)
        assert committed == ["wanted.py"]

    def test_sha_matches_head(self):
        """The returned SHA matches HEAD after a scoped commit."""
        repo = _make_repo()
        (repo / "file.txt").write_text("content\n")
        sha = scoped_git_commit(repo, "add file", allowed_paths=["file.txt"])
        assert sha == _head_short(repo)

    def test_nothing_to_commit_returns_empty(self):
        """When there is nothing new to stage, return empty string."""
        repo = _make_repo()
        # Create a file then commit it so there's nothing dirty.
        (repo / "already.txt").write_text("already\n")
        subprocess.run(["git", "add", "already.txt"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "already"], cwd=repo, check=True, capture_output=True)
        # Now call with a path that is already committed — nothing new to stage.
        sha = scoped_git_commit(repo, "nothing", allowed_paths=["README.md"])
        assert sha == ""

    def test_baseline_status_excludes_unrelated(self):
        """With baseline_status, only touched files are committed."""
        repo = _make_repo()
        # Create two new files.
        (repo / "touched.txt").write_text("touched\n")
        (repo / "untouched.txt").write_text("untouched\n")

        baseline: set[str] = {"README.md", "untouched.txt"}
        sha = scoped_git_commit(
            repo, "baseline commit",
            baseline_status=baseline,
        )
        assert sha != ""
        committed = _committed_files(repo)
        # Only touched.txt should be in the commit.
        assert committed == ["touched.txt"]

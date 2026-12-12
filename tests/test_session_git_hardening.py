"""session._git runs git inside whatever project is open; a hostile repo must not get to run a program.

An independent review (2026-11-28) found session.py's checkpoint, restore and undo ran plain git
with the repository's own config, so a project could name an fsmonitor or hook program."""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from faraday_ops import session as session_mod
from tests.fs_names import SKIP_REASON, accepts_non_utf8_names


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"})


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _script(path: Path, marker: Path) -> Path:
    path.write_text(f"#!/bin/sh\necho ran >> {marker}\nexit 0\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_a_repos_fsmonitor_program_is_not_run(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    marker = tmp_path / "fsmonitor-ran"
    hook = _script(tmp_path / "fsmon.sh", marker)
    _git(root, "config", "core.fsmonitor", str(hook))
    result = session_mod._git(root, "status", "--porcelain")
    assert result.returncode == 0
    assert not marker.exists(), "git ran the repository's fsmonitor program"


def test_a_repos_post_checkout_hook_is_not_run_but_the_file_is_restored(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    marker = tmp_path / "hook-ran"
    _script(root / ".git" / "hooks" / "post-checkout", marker)
    (root / "a.txt").write_text("changed\n", encoding="utf-8")
    result = session_mod._git(root, "checkout", "HEAD", "--", "a.txt")
    assert result.returncode == 0, result.stderr
    assert (root / "a.txt").read_text(encoding="utf-8") == "one\n", "a write through _git must still work"
    assert not marker.exists(), "git ran the repository's hook"


def test_a_non_utf8_filename_comes_back_without_an_error(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    if not accepts_non_utf8_names(root):
        pytest.skip(SKIP_REASON)
    odd = os.fsdecode(b"caf\xe9.txt")
    (root / odd).write_text("x\n", encoding="utf-8")
    names = session_mod._names(session_mod._git(root, "ls-files", "-z", "--others", "--exclude-standard"))
    assert odd in names


def test_the_existing_behaviour_still_holds_for_ordinary_repos(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    assert session_mod._is_repo(root) is True
    (root / "a.txt").write_text("two\n", encoding="utf-8")
    assert session_mod._names(session_mod._git(root, "diff", "--name-only", "-z", "HEAD")) == ["a.txt"]

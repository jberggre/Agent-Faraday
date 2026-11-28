"""Restoring a checkpoint must not write or delete outside the project, even if a directory in the
project was replaced by a symlink after the checkpoint (an independent review, 2026-11-28)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from faraday_ops import session as session_mod


def _repo(tmp_path: Path) -> Path:
    work = tmp_path / "proj"
    work.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    subprocess.run(["git", "init", "-q"], cwd=work, check=True, env=env)
    (work / "keep.txt").write_text("k\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=work, check=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", "i"], cwd=work, check=True, env=env)
    return work


def _manifest(name: str, content: str = "restored\n") -> dict:
    directory = session_mod.checkpoint_root() / "m1" / "files" / name
    directory.parent.mkdir(parents=True, exist_ok=True)
    directory.write_text(content, encoding="utf-8")
    return {"id": "m1", "files": {name: {}}, "absent": [], "skipped": [], "untracked": []}


def test_a_normal_nested_file_is_restored(tmp_path: Path) -> None:
    work = _repo(tmp_path)
    (work / "sub").mkdir()
    result = session_mod._apply_manifest(work, _manifest("sub/f.txt"))
    assert (work / "sub" / "f.txt").read_text(encoding="utf-8") == "restored\n"
    assert not result["failures"]


def test_a_directory_swapped_for_a_symlink_is_not_written_through(tmp_path: Path) -> None:
    work = _repo(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (work / "sub").symlink_to(outside, target_is_directory=True)
    result = session_mod._apply_manifest(work, _manifest("sub/f.txt"))
    assert not (outside / "f.txt").exists(), "restore wrote through a symlinked directory"
    assert any("sub/f.txt" in str(item) for item in result["failures"])


def test_a_name_that_climbs_out_of_the_project_is_refused(tmp_path: Path) -> None:
    work = _repo(tmp_path)
    result = session_mod._apply_manifest(work, _manifest("../escape.txt"))
    assert not (tmp_path / "escape.txt").exists()
    assert any("escape.txt" in str(item) for item in result["failures"])


def test_an_absolute_name_is_refused(tmp_path: Path) -> None:
    work = _repo(tmp_path)
    target = tmp_path / "abs.txt"
    manifest = _manifest("abs-source.txt")
    manifest["files"] = {str(target): {}}
    # the stored copy for an absolute name cannot exist under files/, so the refusal must come first
    result = session_mod._apply_manifest(work, manifest)
    assert not target.exists()
    assert result["failures"]

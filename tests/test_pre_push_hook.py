"""Tests for .githooks/pre-push public-repo safety gate."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPO_ROOT / ".githooks" / "pre-push"


def _git_env(*, scanner: Path | None = None, clear_home: Path | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("FARADAY_PUBLIC_SCAN", "FARADAY_PUBLIC_SCAN_PYTHON")
    }
    env["GIT_AUTHOR_NAME"] = "Test User"
    env["GIT_AUTHOR_EMAIL"] = "test@example.invalid"
    env["GIT_COMMITTER_NAME"] = "Test User"
    env["GIT_COMMITTER_EMAIL"] = "test@example.invalid"
    env["FARADAY_PUBLIC_SCAN_PYTHON"] = sys.executable
    if scanner is not None:
        env["FARADAY_PUBLIC_SCAN"] = str(scanner)
    if clear_home is not None:
        env["HOME"] = str(clear_home)
    return env


def _init_repo_and_bare_remotes(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "config", "core.hooksPath", str(HOOK_PATH.parent)], cwd=work, check=True, capture_output=True)
    (work / "README.md").write_text("public core\n", encoding="utf-8")
    env = _git_env()
    subprocess.run(["git", "add", "README.md"], cwd=work, check=True, env=env, capture_output=True)
    subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=work, check=True, env=env, capture_output=True)
    subprocess.run(["git", "tag", "v0.1.0"], cwd=work, check=True, env=env, capture_output=True)
    subprocess.run(["git", "tag", "internal-only"], cwd=work, check=True, env=env, capture_output=True)
    subprocess.run(["git", "checkout", "-b", "split/core"], cwd=work, check=True, env=env, capture_output=True)
    (work / "note.txt").write_text("branch\n", encoding="utf-8")
    subprocess.run(["git", "add", "note.txt"], cwd=work, check=True, env=env, capture_output=True)
    subprocess.run(["git", "commit", "-m", "Feature branch commit"], cwd=work, check=True, env=env, capture_output=True)
    subprocess.run(["git", "checkout", "main"], cwd=work, check=True, env=env, capture_output=True)

    public_bare = tmp_path / "org" / "Agent-Faraday.git"
    public_bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "--bare", str(public_bare)], check=True, capture_output=True)

    fork_bare = tmp_path / "someone" / "my-fork.git"
    fork_bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "--bare", str(fork_bare)], check=True, capture_output=True)

    subprocess.run(["git", "remote", "add", "public", str(public_bare)], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "fork", str(fork_bare)], cwd=work, check=True, capture_output=True)
    return work, public_bare, fork_bare, env


def _write_scanner(tmp_path: Path, exit_code: int) -> Path:
    scanner = tmp_path / f"scanner_{exit_code}.py"
    scanner.write_text(
        f"import sys\nprint('scanned', sys.argv[1])\nsys.exit({exit_code})\n",
        encoding="utf-8",
    )
    return scanner


def test_pre_push_allows_main_and_v_tag_to_public_when_scanner_passes(tmp_path: Path) -> None:
    work, _pub, _fork, base_env = _init_repo_and_bare_remotes(tmp_path)
    scanner = _write_scanner(tmp_path, 0)
    env = {**base_env, **_git_env(scanner=scanner)}

    res_main = subprocess.run(["git", "push", "public", "main"], cwd=work, env=env, capture_output=True, text=True)
    assert res_main.returncode == 0, res_main.stderr

    res_tag = subprocess.run(["git", "push", "public", "v0.1.0"], cwd=work, env=env, capture_output=True, text=True)
    assert res_tag.returncode == 0, res_tag.stderr


def test_pre_push_blocks_non_main_branch_and_non_v_tag_to_public(tmp_path: Path) -> None:
    work, _pub, _fork, base_env = _init_repo_and_bare_remotes(tmp_path)
    scanner = _write_scanner(tmp_path, 0)
    env = {**base_env, **_git_env(scanner=scanner)}

    res_br = subprocess.run(["git", "push", "public", "split/core"], cwd=work, env=env, capture_output=True, text=True)
    assert res_br.returncode != 0
    assert "only main and v* tags" in res_br.stderr.lower() or "refusing" in res_br.stderr.lower()

    res_tag = subprocess.run(["git", "push", "public", "internal-only"], cwd=work, env=env, capture_output=True, text=True)
    assert res_tag.returncode != 0


def test_pre_push_fails_closed_when_scanner_missing_or_fails(tmp_path: Path) -> None:
    work, _pub, _fork, base_env = _init_repo_and_bare_remotes(tmp_path)

    missing_env = {**base_env, **_git_env(scanner=tmp_path / "does_not_exist.py")}
    res_missing = subprocess.run(["git", "push", "public", "main"], cwd=work, env=missing_env, capture_output=True, text=True)
    assert res_missing.returncode != 0
    assert "scanner" in res_missing.stderr.lower()

    failing_scanner = _write_scanner(tmp_path, 1)
    fail_env = {**base_env, **_git_env(scanner=failing_scanner)}
    res_hit = subprocess.run(["git", "push", "public", "main"], cwd=work, env=fail_env, capture_output=True, text=True)
    assert res_hit.returncode != 0


def test_pre_push_passes_through_non_public_remotes_without_scanner(tmp_path: Path) -> None:
    work, _pub, _fork, base_env = _init_repo_and_bare_remotes(tmp_path)
    fake_home = tmp_path / "empty_home"
    fake_home.mkdir()
    env = {**base_env, **_git_env(clear_home=fake_home)}

    res = subprocess.run(["git", "push", "fork", "split/core"], cwd=work, env=env, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

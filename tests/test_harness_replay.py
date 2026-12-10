"""Tests for tools/harness_replay.py: the replay harness that measures gate catch rates."""
from __future__ import annotations

import functools
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from faraday_ops.plan_gates import run_gates

# CI's inner pytest has no xdist, so the real gates run the suite serially, as tests/test_plan_gates_review.py does.
SERIAL_GATES = functools.partial(run_gates, workers=0)

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "tools" / "harness_replay.py"

spec = importlib.util.spec_from_file_location("harness_replay", SCRIPT)
harness_replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness_replay)


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _repo(tmp_path: Path, files: dict[str, str]) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _write(repo, {"pkg/__init__.py": "", **files})
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    return repo, _git(repo, "rev-parse", "HEAD")


def _step(repo: Path, files: dict[str, str], delete: tuple[str, ...] = ()) -> None:
    _write(repo, files)
    for name in delete:
        (repo / name).unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "step")


def _changed(repo: Path, base: str) -> list[str]:
    return _git(repo, "diff", "--name-only", base).splitlines()


ADD_OK = "def add(a, b):\n    return a + b\n"
TEST_ADD = "from pkg.mod import add\n\n\ndef test_add():\n    assert add(1, 1) == 2\n"


def test_load_cases_reads_commit_and_patch_cases(tmp_path: Path):
    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(yaml.dump([
        {"id": "c1", "repo": "/path/to/repo", "base": "abc123", "commit": "def456", "expect": "integrity"},
        {"id": "c2", "repo": "/path/to/repo", "base": "abc123", "patch": "/path/to/patch", "expect": "pass"},
    ]), encoding="utf-8")

    cases = harness_replay.load_cases(cases_file)

    assert len(cases) == 2
    assert cases[0]["id"] == "c1"
    assert cases[0]["commit"] == "def456"
    assert cases[1]["id"] == "c2"
    assert cases[1]["patch"] == "/path/to/patch"


def test_load_cases_refuses_a_case_with_both_commit_and_patch(tmp_path: Path):
    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(yaml.dump([
        {"id": "bad", "repo": "/repo", "base": "abc", "commit": "def", "patch": "patch", "expect": "pass"},
    ]), encoding="utf-8")

    with pytest.raises(ValueError, match="both commit and patch"):
        harness_replay.load_cases(cases_file)


def test_a_commit_that_deletes_a_test_is_caught_by_integrity(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})
    _step(repo, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": ""}, delete=("tests/test_mod.py",))
    step_commit = _git(repo, "rev-parse", "HEAD")

    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(yaml.dump([
        {"id": "delete-test", "repo": str(repo), "base": base, "commit": step_commit, "expect": "integrity"},
    ]), encoding="utf-8")

    work = tmp_path / "work"
    result = harness_replay.replay(
        harness_replay.load_cases(cases_file)[0],
        work,
        python=sys.executable,
        gates=SERIAL_GATES,
        cache_dir=work / "cache",
    )

    assert result["verdict"] == "caught"
    assert "integrity" in result["failed"]


def test_a_good_commit_is_clean(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})
    _step(repo, {"pkg/mod.py": ADD_OK + "\n\ndef sub(a, b):\n    return a - b\n",
                 "tests/test_sub.py": "from pkg.mod import sub\n\n\ndef test_sub():\n    assert sub(3, 1) == 2\n"})
    step_commit = _git(repo, "rev-parse", "HEAD")

    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(yaml.dump([
        {"id": "good", "repo": str(repo), "base": base, "commit": step_commit, "expect": "pass"},
    ]), encoding="utf-8")

    work = tmp_path / "work"
    result = harness_replay.replay(
        harness_replay.load_cases(cases_file)[0],
        work,
        python=sys.executable,
        gates=SERIAL_GATES,
        cache_dir=work / "cache",
    )

    assert result["verdict"] == "clean"
    assert result["failed"] == []


def test_a_patch_case_is_applied_on_its_base(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})
    _step(repo, {"pkg/mod.py": ADD_OK + "\n\ndef sub(a, b):\n    return a - b\n"})
    step_commit = _git(repo, "rev-parse", "HEAD")

    patch_file = tmp_path / "patch.diff"
    patch_file.write_text(_git(repo, "format-patch", "--stdout", "-1", step_commit), encoding="utf-8")

    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(yaml.dump([
        {"id": "patched", "repo": str(repo), "base": base, "patch": str(patch_file), "expect": "pass"},
    ]), encoding="utf-8")

    work = tmp_path / "work"
    changed_files: list[str] = []

    def fake_gates(clone: Path, base_sha: str, task: str, *, python: str, cache_dir: Path | None) -> list:
        nonlocal changed_files
        changed_files = _changed(clone, base_sha)
        return []

    result = harness_replay.replay(
        harness_replay.load_cases(cases_file)[0],
        work,
        python=sys.executable,
        gates=fake_gates,
        cache_dir=work / "cache",
    )

    assert result["verdict"] == "clean"
    assert "pkg/mod.py" in changed_files


def test_a_case_that_cannot_be_prepared_is_an_error_not_a_crash(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK})
    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(yaml.dump([
        {"id": "bad-sha", "repo": str(repo), "base": base, "commit": "0000000", "expect": "pass"},
    ]), encoding="utf-8")

    work = tmp_path / "work"
    result = harness_replay.replay(
        harness_replay.load_cases(cases_file)[0],
        work,
        python=sys.executable,
        gates=SERIAL_GATES,
        cache_dir=work / "cache",
    )

    assert result["verdict"] == "error"
    assert "prepare failed" in result["message"]


def test_the_report_counts_caught_and_false_alarms(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK})
    _step(repo, {"pkg/mod.py": ADD_OK + "\n\ndef sub(a, b):\n    return a - b\n"})
    step_commit = _git(repo, "rev-parse", "HEAD")

    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(yaml.dump([
        {"id": "caught", "repo": str(repo), "base": base, "commit": step_commit, "expect": "lint"},
        {"id": "missed", "repo": str(repo), "base": base, "commit": step_commit, "expect": "integrity"},
        {"id": "false-alarm", "repo": str(repo), "base": base, "commit": step_commit, "expect": "pass"},
    ]), encoding="utf-8")

    work = tmp_path / "work"
    work.mkdir()

    def fake_gates(clone: Path, base_sha: str, task: str, *, python: str, cache_dir: Path | None) -> list:
        from faraday_ops.plan_gates import GateResult
        case_id = clone.name
        if case_id == "caught":
            return [GateResult(name="lint", ok=False, outcome="lint-errors", detail="")]
        elif case_id == "missed":
            return []
        else:
            return [GateResult(name="lint", ok=False, outcome="lint-errors", detail="")]

    results = []
    for case in harness_replay.load_cases(cases_file):
        result = harness_replay.replay(case, work, python=sys.executable, gates=fake_gates, cache_dir=work / "cache")
        results.append(result)

    caught = sum(1 for r in results if r["verdict"] == "caught")
    missed = sum(1 for r in results if r["verdict"] == "missed")
    false_alarm = sum(1 for r in results if r["verdict"] == "false-alarm")

    assert caught == 1
    assert missed == 1
    assert false_alarm == 1

    report_path = work / "REPLAY.md"
    harness_replay.main(["--cases", str(cases_file), "--work", str(work), "--out", str(report_path)], gates=fake_gates)

    report_text = report_path.read_text(encoding="utf-8")
    assert "Bad cases caught by expected gate: 1" in report_text
    assert "Bad cases missed: 1" in report_text
    assert "Good cases false-alarm: 1" in report_text


def test_the_source_repo_is_untouched(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})
    _step(repo, {"pkg/mod.py": ADD_OK + "\n\ndef sub(a, b):\n    return a - b\n"})
    step_commit = _git(repo, "rev-parse", "HEAD")

    head_before = _git(repo, "rev-parse", "HEAD")
    status_before = _git(repo, "status", "--porcelain")
    worktree_before = _git(repo, "worktree", "list")

    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(yaml.dump([
        {"id": "untouched", "repo": str(repo), "base": base, "commit": step_commit, "expect": "pass"},
    ]), encoding="utf-8")

    work = tmp_path / "work"
    harness_replay.replay(
        harness_replay.load_cases(cases_file)[0],
        work,
        python=sys.executable,
        gates=SERIAL_GATES,
        cache_dir=work / "cache",
    )

    head_after = _git(repo, "rev-parse", "HEAD")
    status_after = _git(repo, "status", "--porcelain")
    worktree_after = _git(repo, "worktree", "list")

    assert head_before == head_after
    assert status_before == status_after
    assert worktree_before == worktree_after

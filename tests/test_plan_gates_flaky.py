"""G3 regressions gate: a test that fails once under load and passes on a second run is flaky, not a regression."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from faraday_ops.plan_gates import GateResult, regressions
from tests.test_plan_gates import _run

PASSING_TEST = "def test_ok():\n    assert 1 + 1 == 2\n"
FAILING_TEST = "def test_ok():\n    assert 1 + 1 == 3\n"

# A test that keeps a counter in a file next to itself: it fails when the counter was 0 and passes after that.
FLAKY_TEST = """from pathlib import Path

COUNTER = Path(__file__).parent / "flaky_counter.txt"


def test_flaky():
    count = int(COUNTER.read_text()) if COUNTER.exists() else 0
    COUNTER.write_text(str(count + 1))
    assert count > 0, "first run fails, second run passes"
"""


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _init_repo(tmp_path: Path, files: dict[str, str]) -> tuple[Path, str]:
    """A git repo with the given files committed as the base; returns (repo, base)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _write(repo, files)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    return repo, _git(repo, "rev-parse", "HEAD")


def _step(repo: Path, files: dict[str, str]) -> None:
    _write(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "step")


def test_a_test_that_fails_once_then_passes_is_flaky_not_a_regression(tmp_path: Path):
    """The step adds a test that fails on its first run and passes on the second; the gate calls it flaky."""
    repo, base = _init_repo(tmp_path, {"tests/test_ok.py": PASSING_TEST})
    _step(repo, {"tests/test_flaky.py": FLAKY_TEST})

    result = regressions(repo, base, python=sys.executable, run=_run, workers=0)

    assert isinstance(result, GateResult)
    assert result.ok is True, result.detail
    assert result.outcome == "flaky"
    assert "tests/test_flaky.py::test_flaky" in result.detail


def test_a_test_that_always_fails_is_still_a_regression(tmp_path: Path):
    """The step makes an existing test fail every time; the gate calls it a regression."""
    repo, base = _init_repo(tmp_path, {"tests/test_ok.py": PASSING_TEST})
    _step(repo, {"tests/test_ok.py": FAILING_TEST})

    result = regressions(repo, base, python=sys.executable, run=_run, workers=0)

    assert isinstance(result, GateResult)
    assert result.ok is False
    assert result.outcome == "regressed"
    assert "tests/test_ok.py::test_ok" in result.detail


def test_the_rerun_names_only_the_new_failures(tmp_path: Path):
    """The second run passes only the failing ids, without -n, and does not re-run the passing test."""
    repo, base = _init_repo(tmp_path, {"tests/test_ok.py": PASSING_TEST})
    _step(repo, {"tests/test_flaky.py": FLAKY_TEST})

    calls: list[list[str]] = []

    def recording_run(argv: list[str], cwd: Path) -> tuple[int, str]:
        calls.append(list(argv))
        return _run(argv, cwd)

    result = regressions(repo, base, python=sys.executable, run=recording_run, workers=0)

    assert result.ok is True, result.detail
    assert result.outcome == "flaky"
    assert len(calls) >= 2
    last_argv = calls[-1]
    assert any("tests/test_flaky.py::test_flaky" in arg for arg in last_argv)
    assert not any("tests/test_ok.py::test_ok" in arg for arg in last_argv)
    assert "-n" not in last_argv


def test_a_rerun_that_does_not_finish_keeps_the_failure(tmp_path: Path):
    """When the second run crashes (exit 2, no result line), the failure stays confirmed."""
    repo, base = _init_repo(tmp_path, {"tests/test_ok.py": PASSING_TEST})
    _step(repo, {"tests/test_flaky.py": FLAKY_TEST})

    def crashing_rerun(argv: list[str], cwd: Path) -> tuple[int, str]:
        if any("::" in arg for arg in argv):
            return (2, "INTERNALERROR")
        return _run(argv, cwd)

    result = regressions(repo, base, python=sys.executable, run=crashing_rerun, workers=0)

    assert isinstance(result, GateResult)
    assert result.ok is False
    assert result.outcome == "regressed"


def test_the_rerun_drops_the_worker_count_when_the_gate_uses_workers(tmp_path: Path):
    """The real gate runs with -n 16: the rerun must drop both "-n" and its value, not crash."""
    repo, base = _init_repo(tmp_path, {"tests/test_ok.py": PASSING_TEST})
    _step(repo, {"tests/test_flaky.py": FLAKY_TEST})

    calls: list[list[str]] = []

    def run(argv: list[str], cwd: Path) -> tuple[int, str]:
        calls.append(list(argv))
        plain = list(argv)  # the inner pytest may have no xdist, so run without it
        if "-n" in plain:
            at = plain.index("-n")
            del plain[at:at + 2]
        return _run(plain, cwd)

    result = regressions(repo, base, python=sys.executable, run=run, workers=4)

    assert result.ok is True, result.detail
    assert result.outcome == "flaky"
    assert calls[0][calls[0].index("-n") + 1] == "4"
    rerun = calls[-1]
    assert "-n" not in rerun and "4" not in rerun
    assert any("tests/test_flaky.py::test_flaky" in arg for arg in rerun)

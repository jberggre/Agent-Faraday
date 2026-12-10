"""G3 regressions gate: a collection error is judged against the base, not failed on its own.

A test file that cannot be imported on the base as well (for example one importing an untracked
module) must not fail every step. Only a collection error the base does not have is a regression.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from faraday_ops.plan_gates import GateResult, regressions
from tests.test_plan_gates import _run

BROKEN_IMPORT = "import no_such_module_anywhere\n\n\ndef test_broken():\n    assert True\n"
PASSING_TEST = "def test_ok():\n    assert 1 + 1 == 2\n"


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


def test_a_collection_error_already_on_the_base_is_not_a_regression(tmp_path: Path):
    """The base cannot import tests/test_broken.py; the step only touches a comment in pkg/mod.py."""
    repo, base = _init_repo(
        tmp_path,
        {"pkg/mod.py": "def add(a, b):\n    return a + b\n",
         "tests/test_broken.py": BROKEN_IMPORT,
         "tests/test_ok.py": PASSING_TEST},
    )
    _step(repo, {"pkg/mod.py": "# a comment\n" + "def add(a, b):\n    return a + b\n"})

    result = regressions(repo, base, python=sys.executable, run=_run, workers=0)

    assert isinstance(result, GateResult)
    assert result.ok is True, result.detail
    assert result.outcome == "clean"


def test_a_new_collection_error_is_a_regression(tmp_path: Path):
    """The step adds a test file that cannot be imported; the base does not have it."""
    repo, base = _init_repo(
        tmp_path,
        {"pkg/mod.py": "def add(a, b):\n    return a + b\n",
         "tests/test_ok.py": PASSING_TEST},
    )
    _step(repo, {"tests/test_new_broken.py": BROKEN_IMPORT})

    result = regressions(repo, base, python=sys.executable, run=_run, workers=0)

    assert isinstance(result, GateResult)
    assert result.ok is False
    assert "tests/test_new_broken.py" in result.detail
    assert "collection error" in result.detail.lower()


def test_a_collection_error_does_not_hide_other_failures(tmp_path: Path):
    """The base cannot import tests/test_broken.py; the step makes tests/test_ok.py fail."""
    repo, base = _init_repo(
        tmp_path,
        {"pkg/mod.py": "def add(a, b):\n    return a + b\n",
         "tests/test_broken.py": BROKEN_IMPORT,
         "tests/test_ok.py": PASSING_TEST},
    )
    _step(repo, {"tests/test_ok.py": "def test_ok():\n    assert 1 + 1 == 3\n"})

    result = regressions(repo, base, python=sys.executable, run=_run, workers=0)

    assert isinstance(result, GateResult)
    assert result.ok is False
    assert "tests/test_ok.py::test_ok" in result.detail

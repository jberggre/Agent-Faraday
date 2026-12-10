"""Tests for the conftest-as-fix detection in red_on_base."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from faraday_ops.plan_gates import GateResult, red_on_base
from tests.test_plan_gates import _run


def _init_repo(tmp_path: Path) -> tuple[Path, str]:
    """Create a git repo with a package and test, return (repo_path, base_commit)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=str(repo), capture_output=True, check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=str(repo), capture_output=True, check=True,
    )

    # Create package
    pkg = repo / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "mod.py").write_text("def add(a, b):\n    return a - b\n")

    # Create test
    tests = repo / "tests"
    tests.mkdir()
    (tests / "test_mod.py").write_text(
        "from pkg.mod import add\n\n\ndef test_add():\n    assert add(1, 1) == 2\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "base"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo), capture_output=True, text=True, check=True,
    )
    base = result.stdout.strip()
    return repo, base


def test_a_fix_in_conftest_is_red(tmp_path: Path):
    """The step adds an autouse fixture to conftest.py that sets an env var, and a test that checks it."""
    repo, base = _init_repo(tmp_path)

    # Base has tests/conftest.py (comment only) and a passing test
    (repo / "tests" / "conftest.py").write_text("# comment only\n")
    (repo / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n")

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "base with conftest"],
        cwd=str(repo), capture_output=True, check=True,
    )

    # The step adds an autouse fixture to conftest.py that sets os.environ["X_BACKSTOP"] = "1"
    (repo / "tests" / "conftest.py").write_text(
        "import os\nimport pytest\n\n\n"
        "@pytest.fixture(autouse=True)\ndef set_backstop(monkeypatch):\n"
        "    monkeypatch.setenv('X_BACKSTOP', '1')\n"
    )
    # And a new test that asserts the env var is set
    (repo / "tests" / "test_backstop.py").write_text(
        "import os\n\n\ndef test_backstop():\n    assert os.environ.get('X_BACKSTOP') == '1'\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "add backstop fixture"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = red_on_base(
        repo, base,
        ["tests/conftest.py", "tests/test_backstop.py"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "red"
    assert result.outcome == "red-conftest"
    assert result.ok is True


def test_a_hollow_test_with_an_unrelated_conftest_change_is_still_hollow(tmp_path: Path):
    """The step adds a comment to conftest.py and a new test that asserts True."""
    repo, base = _init_repo(tmp_path)

    # The step adds a comment to conftest.py
    (repo / "tests" / "conftest.py").write_text("# comment only\n# another comment\n")
    # And a new test that asserts True (hollow)
    (repo / "tests" / "test_hollow.py").write_text("def test_hollow():\n    assert True\n")

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "hollow with conftest comment"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = red_on_base(
        repo, base,
        ["tests/conftest.py", "tests/test_hollow.py"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "red"
    assert result.outcome == "stale-or-hollow"
    assert result.ok is False


def test_a_hollow_test_that_needs_a_new_fixture_is_still_hollow(tmp_path: Path):
    """The step adds a fixture to conftest.py and a test that uses it, but the test is hollow."""
    repo, base = _init_repo(tmp_path)

    # The step adds a fixture to conftest.py
    # A real multi-line string: "\n@pytest" on one line reads as an email address to the public scan.
    (repo / "tests" / "conftest.py").write_text(
        """import pytest


@pytest.fixture
def thing():
    return 1
"""
    )
    # And a new test that uses the fixture but is hollow (asserts thing == 1, which is always true)
    (repo / "tests" / "test_x.py").write_text("def test_x(thing):\n    assert thing == 1\n")

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "hollow with fixture"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = red_on_base(
        repo, base,
        ["tests/conftest.py", "tests/test_x.py"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "red"
    assert result.outcome == "stale-or-hollow"
    assert result.ok is False


def test_a_new_conftest_file_is_removed_for_the_second_run(tmp_path: Path):
    """The step adds tests/sub/conftest.py with an autouse fixture and a test that checks it."""
    repo, base = _init_repo(tmp_path)

    # The step adds tests/sub/conftest.py with the autouse fixture
    sub = repo / "tests" / "sub"
    sub.mkdir(parents=True)
    (sub / "conftest.py").write_text(
        "import os\nimport pytest\n\n\n"
        "@pytest.fixture(autouse=True)\ndef set_backstop(monkeypatch):\n"
        "    monkeypatch.setenv('X_BACKSTOP', '1')\n"
    )
    # And a test that asserts the env var is set
    (sub / "test_sub.py").write_text(
        "import os\n\n\ndef test_sub():\n    assert os.environ.get('X_BACKSTOP') == '1'\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "add sub conftest"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = red_on_base(
        repo, base,
        ["tests/sub/conftest.py", "tests/sub/test_sub.py"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "red"
    assert result.outcome == "red-conftest"
    assert result.ok is True
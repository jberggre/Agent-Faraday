"""Tests for faraday_ops.plan_gates — the G1 red_on_base gate."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from faraday_ops.plan_gates import GateResult, red_on_base


def _run(argv: list[str], cwd: Path) -> tuple[int, str]:
    """Plain subprocess runner for tests (no sandbox)."""
    result = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        cwd=str(cwd),
        timeout=60,
        check=False,
    )
    return (result.returncode, (result.stdout or "") + (result.stderr or ""))


def _init_repo(tmp_path: Path) -> tuple[Path, str]:
    """Create a git repo with a package and test, return (repo_path, base_commit)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@test.com"],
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


def test_red_when_new_test_fails_on_base(tmp_path: Path):
    """Base has add() returning a - b; the step fixes it and adds a test for add(2,3)==5."""
    repo, base = _init_repo(tmp_path)

    # The step fixes add() and adds a new test
    (repo / "pkg" / "mod.py").write_text("def add(a, b):\n    return a + b\n")
    (repo / "tests" / "test_new.py").write_text(
        "from pkg.mod import add\n\n\ndef test_add_correct():\n    assert add(2, 3) == 5\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "fix"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = red_on_base(
        repo, base,
        ["pkg/mod.py", "tests/test_new.py"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "red"
    assert result.outcome == "red"
    assert result.ok is True


def test_hollow_when_new_test_passes_on_base(tmp_path: Path):
    """The step adds a test that already passes on base."""
    repo, base = _init_repo(tmp_path)

    # Add a test that tests something that works in base (add(1,1)==0 which is wrong but passes)
    (repo / "tests" / "test_hollow.py").write_text(
        "from pkg.mod import add\n\n\ndef test_hollow():\n    assert add(1, 1) == 0\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "hollow"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = red_on_base(
        repo, base,
        ["tests/test_hollow.py"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "red"
    assert result.outcome == "stale-or-hollow"
    assert result.ok is False


def test_conftest_from_the_step_is_used_on_base(tmp_path: Path):
    """The step adds tests/conftest.py with a fixture and a failing-on-base test that uses it."""
    repo, base = _init_repo(tmp_path)

    # Add conftest with a fixture
    (repo / "tests" / "conftest.py").write_text(
        "import pytest\n\n\n@pytest.fixture\ndef magic():\n    return 42\n"
    )
    # Add a test that uses the fixture and fails on base (because add returns a-b, not a+b)
    # add(42, 8) = 42 - 8 = 34, but we assert it should be 50 (42 + 8)
    (repo / "tests" / "test_with_fixture.py").write_text(
        "from pkg.mod import add\n\n\ndef test_uses_fixture(magic):\n    assert add(magic, 8) == 50\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "fixture"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = red_on_base(
        repo, base,
        ["tests/conftest.py", "tests/test_with_fixture.py"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "red"
    assert result.outcome == "red"
    assert result.ok is True


def test_import_only_failure_is_weak_red(tmp_path: Path):
    """The new test imports a module the step created (which doesn't exist in base)."""
    repo, base = _init_repo(tmp_path)

    # Add a test that imports a module that doesn't exist in base
    (repo / "tests" / "test_import.py").write_text(
        "from pkg.nonexistent import something\n\n\ndef test_import():\n    pass\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "import"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = red_on_base(
        repo, base,
        ["tests/test_import.py"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "red"
    assert result.outcome == "weak-red"
    assert result.ok is True


def test_product_change_without_tests_fails(tmp_path: Path):
    """Only pkg/mod.py changed (no test files)."""
    repo, base = _init_repo(tmp_path)

    # Change only the product file
    (repo / "pkg" / "mod.py").write_text("def add(a, b):\n    return a + b\n")

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "product only"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = red_on_base(
        repo, base,
        ["pkg/mod.py"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "red"
    assert result.outcome == "no-tests"
    assert result.ok is False


def test_docs_only_step_skips_red(tmp_path: Path):
    """Only README.md changed."""
    repo, base = _init_repo(tmp_path)

    # Change only docs
    (repo / "README.md").write_text("# Updated docs\n")

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "docs"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = red_on_base(
        repo, base,
        ["README.md"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "red"
    assert result.outcome == "not-applicable"
    assert result.ok is True


def test_base_copy_is_removed_afterwards(tmp_path: Path):
    """After the gate no copy folder is left."""
    repo, base = _init_repo(tmp_path)

    # Make a change so the gate actually runs
    (repo / "pkg" / "mod.py").write_text("def add(a, b):\n    return a + b\n")
    (repo / "tests" / "test_new.py").write_text(
        "from pkg.mod import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "change"],
        cwd=str(repo), capture_output=True, check=True,
    )

    # Track temp dirs before
    import tempfile
    before = set(Path(tempfile.gettempdir()).glob("faraday-gate-*"))

    result = red_on_base(
        repo, base,
        ["pkg/mod.py", "tests/test_new.py"],
        python=sys.executable,
        run=_run,
    )

    # Track temp dirs after
    after = set(Path(tempfile.gettempdir()).glob("faraday-gate-*"))

    # The gate should have completed
    assert isinstance(result, GateResult)
    # No new temp dirs should remain (the one created was removed)
    new_dirs = after - before
    assert len(new_dirs) == 0, f"Temp dirs left behind: {new_dirs}"
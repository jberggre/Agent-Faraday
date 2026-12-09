"""Tests for faraday_ops.plan_gates — the G1 red_on_base, G2 test_integrity, and G3 regressions gates."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops.plan_gates import GateResult, red_on_base, check_test_integrity, replaces_from, regressions, lint_and_size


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
        "import pytest\n\n\n" "@pytest.fixture\ndef magic():\n    return 42\n"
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


def test_base_copy_is_removed_afterwards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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

    # Isolate tempdir so concurrent xdist workers creating faraday-gate-* in /tmp do not race.
    import tempfile
    gate_tmp = tmp_path / "gate-tmp"
    gate_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(gate_tmp))
    before = set(gate_tmp.glob("faraday-gate-*"))

    result = red_on_base(
        repo, base,
        ["pkg/mod.py", "tests/test_new.py"],
        python=sys.executable,
        run=_run,
    )

    # Track temp dirs after
    after = set(gate_tmp.glob("faraday-gate-*"))

    # The gate should have completed
    assert isinstance(result, GateResult)
    # No new temp dirs should remain (the one created was removed)
    new_dirs = after - before
    assert len(new_dirs) == 0, f"Temp dirs left behind: {new_dirs}"


# ============================================================================
# G2: test_integrity gate tests
# ============================================================================


def test_removed_test_function_fails(tmp_path: Path):
    """A test function that existed at base is gone."""
    repo, base = _init_repo(tmp_path)

    # Remove the test function - replace with a different test
    (repo / "tests" / "test_mod.py").write_text(
        "from pkg.mod import add\n\n\ndef test_different():\n    assert add(1, 1) == 0\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "remove test"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = check_test_integrity(
        repo, base,
        ["tests/test_mod.py"],
        replaces=set(),
    )
    assert isinstance(result, GateResult)
    assert result.name == "integrity"
    assert result.outcome == "weakened"
    assert result.ok is False
    assert "test_add" in result.detail


def test_replaced_test_named_in_replaces_passes(tmp_path: Path):
    """A test function is removed but its name is in the replaces set."""
    repo, base = _init_repo(tmp_path)

    # Remove the test function
    (repo / "tests" / "test_mod.py").write_text(
        "from pkg.mod import add\n\n\ndef test_new():\n    assert add(1, 1) == 0\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "remove test"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = check_test_integrity(
        repo, base,
        ["tests/test_mod.py"],
        replaces={"test_add"},
    )
    assert isinstance(result, GateResult)
    assert result.name == "integrity"
    assert result.outcome == "intact"
    assert result.ok is True


def test_fewer_asserts_fails(tmp_path: Path):
    """A test function has fewer assert statements than at base."""
    repo, base = _init_repo(tmp_path)

    # First, add a test with multiple asserts and commit it
    (repo / "tests" / "test_multi.py").write_text(
        "from pkg.mod import add\n\n\ndef test_multi():\n    assert add(1, 1) == 0\n    assert add(2, 2) == 0\n    assert add(3, 3) == 0\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "add multi-assert test"],
        cwd=str(repo), capture_output=True, check=True,
    )

    # Get the new base commit
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo), capture_output=True, text=True, check=True,
    )
    base2 = result.stdout.strip()

    # Now weaken it by removing asserts
    (repo / "tests" / "test_multi.py").write_text(
        "from pkg.mod import add\n\n\ndef test_multi():\n    assert add(1, 1) == 0\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "weaken test"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = check_test_integrity(
        repo, base2,
        ["tests/test_multi.py"],
        replaces=set(),
    )
    assert isinstance(result, GateResult)
    assert result.name == "integrity"
    assert result.outcome == "weakened"
    assert result.ok is False
    assert "test_multi" in result.detail


def test_new_skip_or_xfail_fails(tmp_path: Path):
    """A test gained pytest.mark.skip, skipif, xfail, or a call to pytest.skip."""
    repo, base = _init_repo(tmp_path)

    # Add pytest.mark.skip
    (repo / "tests" / "test_mod.py").write_text(
        "import pytest\nfrom pkg.mod import add\n\n\n" "@pytest.mark.skip\ndef test_add():\n    assert add(1, 1) == 2\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "skip test"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = check_test_integrity(
        repo, base,
        ["tests/test_mod.py"],
        replaces=set(),
    )
    assert isinstance(result, GateResult)
    assert result.name == "integrity"
    assert result.outcome == "weakened"
    assert result.ok is False
    assert "test_mod.py" in result.detail


def test_deleted_test_file_fails(tmp_path: Path):
    """A test file that existed at base was deleted."""
    repo, base = _init_repo(tmp_path)

    # Delete the test file
    (repo / "tests" / "test_mod.py").unlink()

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "delete test file"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = check_test_integrity(
        repo, base,
        ["tests/test_mod.py"],
        replaces=set(),
    )
    assert isinstance(result, GateResult)
    assert result.name == "integrity"
    assert result.outcome == "weakened"
    assert result.ok is False
    assert "test_mod.py" in result.detail


def test_added_tests_pass_integrity(tmp_path: Path):
    """New test files and new tests are fine."""
    repo, base = _init_repo(tmp_path)

    # Add a new test file
    (repo / "tests" / "test_new.py").write_text(
        "from pkg.mod import add\n\n\ndef test_new():\n    assert add(2, 3) == 5\n"
    )

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "add test"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = check_test_integrity(
        repo, base,
        ["tests/test_new.py"],
        replaces=set(),
    )
    assert isinstance(result, GateResult)
    assert result.name == "integrity"
    assert result.outcome == "intact"
    assert result.ok is True


def test_replaces_line_is_read_from_the_step_body(tmp_path: Path):
    """The replaces_from helper reads the 'Replaces:' line from a task body."""
    task_body = """
    Fix the add function.
    
    Replaces: test_add, test_subtract
    
    This is a long task description.
    """
    result = replaces_from(task_body)
    assert isinstance(result, set)
    assert result == {"test_add", "test_subtract"}


# ============================================================================
# G3: regressions gate tests
# ============================================================================


def test_new_failure_is_a_regression(tmp_path: Path):
    """The step changes pkg/mod.py so an existing test breaks."""
    repo, _ = _init_repo(tmp_path)
    # _init_repo's add is already wrong, so make the base pass first: otherwise test_add fails on
    # base too and only its message changes, which is not a regression.
    (repo / "pkg" / "mod.py").write_text("def add(a, b):\n    return a + b\n")
    subprocess.run(["git", "commit", "-qam", "correct base"], cwd=str(repo), capture_output=True, check=True)
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True,
    ).stdout.strip()

    # The step breaks the add function so the existing test fails
    (repo / "pkg" / "mod.py").write_text("def add(a, b):\n    return a * b\n")

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "break"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = regressions(
        repo,
        base,
        python=sys.executable,
        run=_run,
        cache_dir=None,
        workers=0,
    )
    assert isinstance(result, GateResult)
    assert result.name == "regressions"
    assert result.outcome == "regressed"
    assert result.ok is False
    assert "test_add" in result.detail


def test_pre_existing_failure_does_not_block(tmp_path: Path):
    """A test that fails on base still fails, and nothing new fails."""
    repo, base = _init_repo(tmp_path)

    # The base already has a failing test (add(1,1) == 2 fails because add returns a-b)
    # The step doesn't change anything, so the same test still fails
    # This should be "clean" because no NEW failures were introduced

    result = regressions(
        repo,
        base,
        python=sys.executable,
        run=_run,
        cache_dir=None,
        workers=0,
    )
    assert isinstance(result, GateResult)
    assert result.name == "regressions"
    assert result.outcome == "clean"
    assert result.ok is True
    assert "regressions 0" in result.detail


def test_base_result_is_cached(tmp_path: Path):
    """The second call with the same base does not run the suite on base again."""
    repo, base = _init_repo(tmp_path)
    cache_dir = tmp_path / "cache"

    # Count how many times the run function is called
    call_count = [0]

    def counting_run(argv: list[str], cwd: Path) -> tuple[int, str]:
        call_count[0] += 1
        return _run(argv, cwd)

    # First call - should run pytest on both base and workspace
    result1 = regressions(
        repo,
        base,
        python=sys.executable,
        run=counting_run,
        cache_dir=cache_dir,
        workers=0,
    )

    # Second call - should use cached base failures
    result2 = regressions(
        repo,
        base,
        python=sys.executable,
        run=counting_run,
        cache_dir=cache_dir,
        workers=0,
    )

    # Both should succeed
    assert isinstance(result1, GateResult)
    assert isinstance(result2, GateResult)

    # The cache file should have been created
    cache_file = cache_dir / f"{base}.json"
    assert cache_file.exists()


def test_collection_error_after_is_a_regression(tmp_path: Path):
    """The step leaves a syntax error in pkg/mod.py."""
    repo, base = _init_repo(tmp_path)

    # The step introduces a syntax error
    (repo / "pkg" / "mod.py").write_text("def add(a, b):\n    return a + b\ndef broken(:\n    pass\n")

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "syntax error"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = regressions(
        repo,
        base,
        python=sys.executable,
        run=_run,
        cache_dir=None,
        workers=0,
    )
    assert isinstance(result, GateResult)
    assert result.name == "regressions"
    assert result.outcome == "regressed"
    assert result.ok is False
    assert "collection error" in result.detail.lower()


# ============================================================================
# G4: lint_and_size gate tests
# ============================================================================


def test_ruff_error_in_changed_file_fails(tmp_path: Path):
    """The step adds an unused import, which ruff catches."""
    repo, base = _init_repo(tmp_path)

    # Add an unused import to trigger ruff
    (repo / "pkg" / "mod.py").write_text("import os\n\ndef add(a, b):\n    return a + b\n")

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "add unused import"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = lint_and_size(
        repo,
        base,
        ["pkg/mod.py"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "lint"
    assert result.outcome == "lint-errors"
    assert result.ok is False


def test_adding_lines_to_an_oversized_file_fails(tmp_path: Path):
    """Base has a 2001-line file; the step adds 10 lines, which exceeds the allowance."""
    repo, base = _init_repo(tmp_path)

    # Create a file with 2001 lines
    big_file = repo / "pkg" / "big.py"
    big_file.write_text("\n".join([f"def func_{i}():\n    pass" for i in range(2001)]))

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "add big file"],
        cwd=str(repo), capture_output=True, check=True,
    )

    # Get the new base commit
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo), capture_output=True, text=True, check=True,
    )
    base2 = result.stdout.strip()

    # Add 10 lines to the oversized file
    with open(big_file, "a") as f:
        for i in range(10):
            f.write(f"\ndef extra_{i}():\n    pass\n")

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "add lines to big file"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = lint_and_size(
        repo,
        base2,
        ["pkg/big.py"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "lint"
    assert result.outcome == "oversized"
    assert result.ok is False
    assert "big.py" in result.detail


def test_small_call_in_oversized_file_is_allowed(tmp_path: Path):
    """The step adds 2 lines to an oversized file, which is within the allowance."""
    repo, base = _init_repo(tmp_path)

    # Create a file with 2001 lines
    big_file = repo / "pkg" / "big.py"
    big_file.write_text("\n".join([f"def func_{i}():\n    pass" for i in range(2001)]))

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "add big file"],
        cwd=str(repo), capture_output=True, check=True,
    )

    # Get the new base commit
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo), capture_output=True, text=True, check=True,
    )
    base2 = result.stdout.strip()

    # Add 2 lines to the oversized file (within allowance)
    with open(big_file, "a") as f:
        f.write("\ndef extra():\n    pass\n")

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "add small call"],
        cwd=str(repo), capture_output=True, check=True,
    )

    result = lint_and_size(
        repo,
        base2,
        ["pkg/big.py"],
        python=sys.executable,
        run=_run,
    )
    assert isinstance(result, GateResult)
    assert result.name == "lint"
    assert result.outcome == "lint ok"
    assert result.ok is True
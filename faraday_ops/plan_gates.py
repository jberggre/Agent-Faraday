"""Gate G1: red_on_base — run the step's tests against the code from before the step.
Gate G2: test_integrity — detect weakened or removed tests."""
from __future__ import annotations

import ast
import contextlib
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable

from .workbench import sandbox

_GIT_CONFIG = (
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.attributesFile=/dev/null",
    "-c", "core.fsmonitor=false",
    "-c", "core.autocrlf=false",
    "-c", "core.sparseCheckout=false",
    "-c", "core.sparseCheckoutCone=false",
    "-c", "filter.lfs.clean=",
    "-c", "filter.lfs.smudge=",
    "-c", "filter.lfs.process=",
    "-c", "filter.lfs.required=false",
    "-c", "submodule.recurse=false",
)

_IMPORT_ERRORS = ("ImportError", "ModuleNotFoundError", "error collecting")


@dataclass(frozen=True)
class GateResult:
    name: str
    ok: bool
    outcome: str
    detail: str


def summarize(results: list[GateResult]) -> str:
    """One short summary line."""
    parts: list[str] = []
    for r in results:
        parts.append(f"{r.outcome} {'ok' if r.ok else 'FAIL'}")
    return ", ".join(parts) if parts else "no gates"


def _default_runner(argv: list[str], cwd: Path) -> tuple[int, str]:
    """Run argv inside the workspace-write sandbox, return (exit_code, combined_output)."""
    wrapped = sandbox.wrap(argv, cwd, "workspace-write")
    result = subprocess.run(
        wrapped,
        capture_output=True,
        text=True,
        cwd=str(cwd),
        timeout=120,
        check=False,
    )
    return (result.returncode, (result.stdout or "") + (result.stderr or ""))


def _git_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "USER") if k in os.environ}
    env.update({
        "HOME": "/tmp",
        "TMPDIR": "/tmp",
        "PYTHONDONTWRITEBYTECODE": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
    })
    return env


def _git(project: Path, args: list[str], *, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    command = ["git", "-C", str(project), *_GIT_CONFIG, *args]
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
        check=False,
    )


def _remove_tree(path: Path) -> None:
    """Delete a copy even where the program took permissions away; links are not followed."""
    for folder, names, _files in os.walk(path, topdown=True, followlinks=False):
        for name in [".", *names]:
            entry = os.path.join(folder, name)
            if not os.path.islink(entry):
                with contextlib.suppress(OSError):
                    os.chmod(entry, 0o700)
    shutil.rmtree(path, ignore_errors=True)


def _make_base_copy(workspace: Path, base: str) -> Path:
    """Export base into a new folder, then copy tests/ from the workspace on top."""
    root = Path(tempfile.mkdtemp(prefix="faraday-gate-", dir=tempfile.gettempdir()))
    root.chmod(0o700)
    tree = root / "base"
    tree.mkdir(mode=0o700)

    env = _git_env()
    private_env = {**env, "GIT_INDEX_FILE": str(root / "index")}

    # Export the base commit into the tree
    _git(workspace, ["read-tree", base], env=private_env)
    _git(workspace, ["checkout-index", "--all", f"--prefix={tree}/"], env=private_env)

    # Copy tests/ from the workspace on top (conftest.py, fixtures, etc.)
    ws_tests = workspace / "tests"
    if ws_tests.is_dir():
        dst_tests = tree / "tests"
        if dst_tests.exists():
            shutil.rmtree(dst_tests)
        shutil.copytree(ws_tests, dst_tests, symlinks=True)

    return root


def _classify_changed(changed: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Split changed files into (test_files, product_files, other_files)."""
    test_files: list[str] = []
    product_files: list[str] = []
    other_files: list[str] = []
    for f in changed:
        p = PurePosixPath(f)
        parts = p.parts
        if len(parts) >= 2 and parts[0] == "tests":
            test_files.append(f)
        elif p.suffix in (".py", ".js"):
            product_files.append(f)
        else:
            other_files.append(f)
    return test_files, product_files, other_files


def _count_pytest_results(output: str) -> tuple[int, int]:
    """Parse pytest output to get (failed_count, total_ran). Returns (0, 0) if unparseable."""
    # Look for patterns like "1 failed", "2 failed, 3 passed"
    m = re.search(r"(\d+) failed", output)
    failed = int(m.group(1)) if m else 0
    # Look for total: "X passed", "X failed, Y passed", etc.
    passed_m = re.search(r"(\d+) passed", output)
    passed = int(passed_m.group(1)) if passed_m else 0
    total = failed + passed
    return failed, total


def red_on_base(
    workspace: Path,
    base: str,
    changed: list[str],
    *,
    python: str,
    run: Callable[[list[str], Path], tuple[int, str]] | None = None,
) -> GateResult:
    """Run the step's tests against the code from before the step."""
    runner = run or _default_runner

    test_files, product_files, other_files = _classify_changed(changed)

    # Only docs or other non-code files changed
    if not test_files and not product_files:
        return GateResult(
            name="red", ok=True, outcome="not-applicable",
            detail="only docs or other non-code files changed",
        )

    # Product files changed but no test files
    if product_files and not test_files:
        return GateResult(
            name="red", ok=False, outcome="no-tests",
            detail="product files changed but no test files",
        )

    # There are test files — run them against the base copy
    base_copy = _make_base_copy(workspace, base)
    try:
        base_tree = base_copy / "base"
        # Build the pytest command for the changed test files
        test_paths = [str(base_tree / f) for f in test_files]
        argv = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", *test_paths]
        exit_code, output = runner(argv, base_tree)

        # Check for import-only failures
        has_import_error = any(marker in output for marker in _IMPORT_ERRORS)

        if exit_code == 2 or has_import_error:
            return GateResult(
                name="red", ok=True, outcome="weak-red",
                detail="the tests only failed to import on the old code",
            )

        if exit_code == 1:
            failed, total = _count_pytest_results(output)
            return GateResult(
                name="red", ok=True, outcome="red",
                detail=f"{failed} failed out of {total} ran",
            )

        # exit_code == 0: tests pass on base
        file_list = ", ".join(test_files)
        return GateResult(
            name="red", ok=False, outcome="stale-or-hollow",
            detail=f"these tests pass without your change: either the defect is already fixed or the test cannot fail: {file_list}",
        )
    finally:
        _remove_tree(base_copy)


def replaces_from(task_body: str) -> set[str]:
    """Read the 'Replaces:' line from a task body and return the set of test names."""
    for line in task_body.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("replaces:"):
            # Extract everything after "Replaces:"
            after = stripped[len("replaces:"):].strip()
            if after:
                # Split on comma and strip whitespace
                names = [n.strip() for n in after.split(",") if n.strip()]
                return set(names)
    return set()


def _extract_test_functions(source: str) -> dict[str, int]:
    """Parse Python source and return a dict mapping test function names to assert counts."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    
    result = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            # Count assert statements in this function
            assert_count = 0
            for child in ast.walk(node):
                if isinstance(child, ast.Assert):
                    assert_count += 1
            result[node.name] = assert_count
    return result


def _has_skip_or_xfail(source: str) -> bool:
    """Check if source contains pytest.mark.skip, skipif, xfail, or pytest.skip calls."""
    # Look for decorators with skip/xfail
    if re.search(r"@pytest\.mark\.(skip|skipif|xfail)", source):
        return True
    # Look for pytest.skip calls
    if re.search(r"pytest\.skip\s*\(", source):
        return True
    return False


def check_test_integrity(
    workspace: Path,
    base: str,
    changed: list[str],
    replaces: set[str],
) -> GateResult:
    """Check that tests were not weakened or removed."""
    # Get test files that changed
    test_files = [f for f in changed if f.startswith("tests/") and f.endswith(".py")]
    
    if not test_files:
        return GateResult(
            name="integrity",
            ok=True,
            outcome="intact",
            detail="no test files changed",
        )
    
    problems = []
    env = _git_env()
    
    for test_file in test_files:
        current_file = workspace / test_file
        
        # Check if file was deleted
        if not current_file.exists():
            problems.append(f"{test_file}: file deleted")
            continue
        
        # Get the base version of this file from git
        base_result = _git(workspace, ["show", f"{base}:{test_file}"], env=env)
        base_source = base_result.stdout if base_result.returncode == 0 else ""
        current_source = current_file.read_text(encoding="utf-8")
        
        base_tests = _extract_test_functions(base_source)
        current_tests = _extract_test_functions(current_source)
        
        # Check for removed test functions
        for test_name in base_tests:
            if test_name not in current_tests and test_name not in replaces:
                problems.append(f"{test_file}: test function {test_name} removed")
        
        # Check for fewer asserts
        for test_name, base_count in base_tests.items():
            if test_name in current_tests:
                current_count = current_tests[test_name]
                if current_count < base_count:
                    problems.append(f"{test_file}: test {test_name} has fewer asserts ({current_count} < {base_count})")
        
        # Check for new skip/xfail
        if _has_skip_or_xfail(current_source) and not _has_skip_or_xfail(base_source):
            problems.append(f"{test_file}: new skip or xfail marker added")
    
    if problems:
        return GateResult(
            name="integrity",
            ok=False,
            outcome="weakened",
            detail="; ".join(problems),
        )
    
    return GateResult(
        name="integrity",
        ok=True,
        outcome="intact",
        detail="all tests intact",
    )


def run_gates(
    workspace: Path,
    base: str,
    task: str,
    *,
    python: str,
    run: Callable[[list[str], Path], tuple[int, str]] | None = None,
    cache_dir: Path | None = None,
    workers: int = 16,
) -> list[GateResult]:
    """Run all gates for a step."""
    env = _git_env()
    # Get changed files: git diff --name-only base + untracked
    diff_result = _git(workspace, ["diff", "--name-only", base], env=env)
    changed = [f for f in diff_result.stdout.strip().splitlines() if f] if diff_result.returncode == 0 else []

    untracked_result = _git(workspace, ["ls-files", "--others", "--exclude-standard"], env=env)
    untracked = [f for f in untracked_result.stdout.strip().splitlines() if f] if untracked_result.returncode == 0 else []

    all_changed = list(dict.fromkeys(changed + untracked))
    
    replaces = replaces_from(task)

    return [
        red_on_base(workspace, base, all_changed, python=python, run=run),
        check_test_integrity(workspace, base, all_changed, replaces),
    ]
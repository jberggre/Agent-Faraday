"""Gate G1: red_on_base — run the step's tests against the code from before the step.
Gate G2: test_integrity — detect weakened or removed tests.
Gate G3: regressions — detect new test failures compared to base."""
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


# A full suite with -n 16 takes minutes, so the limit is generous; an overrun is reported, never raised.
RUN_TIMEOUT_S = 1800
TIMED_OUT = 124


def _default_runner(argv: list[str], cwd: Path, timeout: float = RUN_TIMEOUT_S) -> tuple[int, str]:
    """Run argv inside the workspace-write sandbox, return (exit_code, combined_output)."""
    wrapped = sandbox.wrap(argv, cwd, "workspace-write")
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        result = subprocess.run(
            wrapped,
            capture_output=True,
            text=True,
            cwd=str(cwd),
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        partial = exc.stdout or b""
        text = partial.decode("utf-8", "replace") if isinstance(partial, bytes) else str(partial)
        return (TIMED_OUT, f"timed out after {timeout:.0f} s\n{text[-2000:]}")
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


class BaseUnavailable(RuntimeError):
    """The base commit could not be exported, so no gate can compare against it."""


_BASE_ISOLATION_BOOTSTRAP = """\
import pathlib, runpy, sys
ws = pathlib.Path(sys.argv[1]).resolve()
bt = pathlib.Path(sys.argv[2]).resolve()
pfx = pathlib.Path(sys.prefix).resolve()
def _same(p, root):
    try:
        return pathlib.Path(p).resolve() == root
    except Exception:
        return False
def _in_ws_src(p):
    try:
        rp = pathlib.Path(p).resolve()
        if rp == pfx or rp.is_relative_to(pfx):
            return False
        return rp == ws or rp.is_relative_to(ws)
    except Exception:
        return False
sys.path[:] = [str(bt)] + [p for p in sys.path if not (p and _same(p, ws)) and "__editable__." not in str(p)]
def _finder_in_ws(f):
    mod = sys.modules.get(getattr(f, "__module__", ""))
    m = getattr(mod, "MAPPING", None) or getattr(f, "MAPPING", None)
    return isinstance(m, dict) and any(_in_ws_src(v) for v in m.values())
sys.meta_path[:] = [f for f in sys.meta_path if not _finder_in_ws(f)]
sys.argv = ["pytest", *sys.argv[3:]]
runpy.run_module("pytest", run_name="__main__")
"""


def _base_pytest_argv(python: str, workspace: Path, base_tree: Path, pytest_flags: list[str]) -> list[str]:
    """Run pytest on *base_tree* while stripping editable finders/paths pointing at *workspace*."""
    return [python, "-c", _BASE_ISOLATION_BOOTSTRAP, str(workspace), str(base_tree), *pytest_flags]


def _make_base_copy(workspace: Path, base: str, *, overlay_tests: bool = True) -> Path:
    """Export base into a new folder; with overlay_tests, copy tests/ from the workspace on top."""
    root = Path(tempfile.mkdtemp(prefix="faraday-gate-", dir=tempfile.gettempdir()))
    root.chmod(0o700)
    tree = root / "base"
    tree.mkdir(mode=0o700)

    env = _git_env()
    private_env = {**env, "GIT_INDEX_FILE": str(root / "index")}

    # Export the base commit into the tree
    for args in (["read-tree", base], ["checkout-index", "--all", f"--prefix={tree}/"]):
        done = _git(workspace, args, env=private_env)
        if done.returncode != 0:
            _remove_tree(root)
            raise BaseUnavailable(f"git {args[0]} failed for base {base!r}: {done.stderr.strip()[:300]}")

    # Copy tests/ from the workspace on top (conftest.py, fixtures, etc.)
    ws_tests = workspace / "tests"
    if overlay_tests and ws_tests.is_dir():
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


def _is_test_module(path: str) -> bool:
    name = PurePosixPath(path).name
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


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

    # No Python test changed but a Node test did: the node gate checks the step, whatever else changed
    from .plan_gates_node import is_node_test
    if not test_files and any(is_node_test(f) for f in changed):
        return GateResult(name="red", ok=True, outcome="node-only", detail="only Node tests changed; the node gate checks them")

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

    # Only test modules that still exist can run; helpers and conftest ride along in the overlay.
    runnable = [f for f in test_files if _is_test_module(f) and (workspace / f).is_file()]
    if not runnable:
        if product_files:
            return GateResult(
                name="red", ok=False, outcome="no-tests",
                detail="product files changed but no test module was added or changed",
            )
        return GateResult(
            name="red", ok=True, outcome="not-applicable",
            detail="only test helpers or removed tests changed",
        )

    # There are test files — run them against the base copy
    base_copy = _make_base_copy(workspace, base)
    try:
        base_tree = base_copy / "base"
        # Build the pytest command for the changed test files
        test_paths = [str(base_tree / f) for f in runnable]
        argv = _base_pytest_argv(python, workspace, base_tree, ["-q", "-p", "no:cacheprovider", *test_paths])
        exit_code, output = runner(argv, base_tree)

        # Check for import-only failures (never treat missing pytest itself as weak-red or red)
        missing_pytest = "No module named 'pytest'" in output or "No module named pytest" in output
        if missing_pytest:
            return GateResult(
                name="red", ok=False, outcome="error",
                detail=f"the tests could not run on the old code (exit {exit_code}): {output.strip()[-1500:]}",
            )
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

        if exit_code != 0:
            return GateResult(
                name="red", ok=False, outcome="error",
                detail=f"the tests could not run on the old code (exit {exit_code}): {output.strip()[-1500:]}",
            )

        # exit_code == 0: tests pass on base
        # Check if conftest.py is the fix: if so, restore base version and re-run
        changed_conftests = [f for f in test_files if PurePosixPath(f).name == "conftest.py"]
        
        if not changed_conftests:
            file_list = ", ".join(runnable)
            return GateResult(
                name="red", ok=False, outcome="stale-or-hollow",
                detail=f"these tests pass without your change: either the defect is already fixed or the test cannot fail: {file_list}",
            )
        
        # Restore base version of each changed conftest.py
        env = _git_env()
        for conftest_path in changed_conftests:
            full_path = base_tree / conftest_path
            result = _git(workspace, ["show", f"{base}:{conftest_path}"], env=env)
            if result.returncode == 0:
                full_path.write_text(result.stdout, encoding="utf-8")
            else:
                # Base did not have this file; delete it
                with contextlib.suppress(OSError):
                    full_path.unlink()
        
        # Re-run pytest
        exit_code2, output2 = runner(argv, base_tree)
        
        # Check if it now fails (exit 1) and the output does NOT contain fixture errors
        if exit_code2 == 1 and not ("fixture '" in output2 and "' not found" in output2):
            failed, total = _count_pytest_results(output2)
            file_list = ", ".join(changed_conftests)
            return GateResult(
                name="red", ok=True, outcome="red-conftest",
                detail=f"the tests pass with the step's conftest.py and fail without it, so the fix is in: {file_list}; {failed} failed out of {total} ran",
            )
        
        # Otherwise, still stale-or-hollow
        file_list = ", ".join(runnable)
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


def red_waiver(task: str) -> str:
    """Read the 'Red: none' waiver line from a task body and return the reason, or '' if absent or empty."""
    for line in task.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("red: none"):
            # Extract everything after "Red: none"
            after = stripped[len("red: none"):].strip()
            # Strip leading spaces, dashes and colons
            after = after.lstrip(" -:")
            if after:
                return after
    return ""


def _count_asserts(node: ast.AST) -> int:
    """Assert statements, assert* method calls (unittest, mocks) and pytest.raises/warns blocks."""
    count = 0
    for child in ast.walk(node):
        if isinstance(child, ast.Assert):
            count += 1
        elif isinstance(child, ast.Call):
            func = child.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if name.startswith("assert") or name in ("raises", "warns"):
                count += 1
    return count


def _extract_test_functions(source: str) -> dict[str, int]:
    """Map each test to its assert count, keyed by its qualified name (TestClass.test_x or test_x)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}

    result: dict[str, int] = {}

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                result[f"{prefix}{node.name}"] = _count_asserts(node)

    visit(tree.body, "")
    return result


_SKIP_MARKERS = re.compile(r"@pytest\.mark\.(?:skip|skipif|xfail)\b|\bpytest\.(?:skip|xfail)\s*\(|@unittest\.skip")
_MARK_SKIPS = frozenset(("skip", "skipif", "xfail"))
_UNITTEST_SKIPS = frozenset(("skip", "skipIf", "skipUnless", "expectedFailure"))


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    if isinstance(node, ast.Attribute):
        head = _dotted(node.value)
        return f"{head}.{node.attr}" if head else node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _is_skip_mark(node: ast.AST) -> bool:
    parts = _dotted(node).split(".")
    if len(parts) >= 2 and parts[-2] == "mark" and parts[-1] in _MARK_SKIPS:
        return True
    return parts[-1] in _UNITTEST_SKIPS and (parts[0] == "unittest" or len(parts) == 1)


def _skip_count(source: str) -> int:
    """How many skip or xfail markers and calls the code holds (text inside strings does not count)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return len(_SKIP_MARKERS.findall(source))
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            count += sum(1 for d in node.decorator_list if _is_skip_mark(d))
        elif isinstance(node, ast.Call) and _dotted(node.func) in ("pytest.skip", "pytest.xfail"):
            count += 1
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            values = node.value.elts if isinstance(node.value, (ast.List, ast.Tuple)) else [node.value]
            count += sum(1 for v in values if _is_skip_mark(v))
    return count


def _replaced(qualified: str, replaces: set[str]) -> bool:
    return qualified in replaces or qualified.rsplit(".", 1)[-1] in replaces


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
        
        # Get the base version of this file from git
        base_result = _git(workspace, ["show", f"{base}:{test_file}"], env=env)
        if base_result.returncode != 0:
            continue  # a new file has nothing to weaken; red_on_base catches one that cannot fail
        base_source = base_result.stdout
        base_tests = _extract_test_functions(base_source)

        # A deleted file is fine only when the step's Replaces: line names every test it held
        if not current_file.exists():
            kept_out = [t for t in base_tests if not _replaced(t, replaces)]
            if kept_out:
                problems.append(f"{test_file}: file deleted with {len(kept_out)} tests not named in Replaces: "
                                + ", ".join(kept_out[:10]))
            continue

        current_source = current_file.read_text(encoding="utf-8", errors="replace")
        current_tests = _extract_test_functions(current_source)

        # Check for removed test functions
        for test_name in base_tests:
            if test_name not in current_tests and not _replaced(test_name, replaces):
                problems.append(f"{test_file}: test function {test_name} removed")
        
        # Check for fewer asserts
        for test_name, base_count in base_tests.items():
            if test_name in current_tests:
                current_count = current_tests[test_name]
                if current_count < base_count:
                    problems.append(f"{test_file}: test {test_name} has fewer asserts ({current_count} < {base_count})")
        
        # Check for new skip/xfail
        if _skip_count(current_source) > _skip_count(base_source):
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


def _node_id(rest: str) -> str:
    """The test id from a summary line's remainder, without pytest's ' - message' suffix."""
    at = rest.find(" - ")
    while at != -1:
        head = rest[:at]
        if head.count("[") == head.count("]"):
            return head.strip()
        at = rest.find(" - ", at + 3)
    return rest.strip()


def _parse_failed_ids(output: str) -> set[str]:
    """Test ids from 'FAILED id - msg' and 'ERROR id - msg' summary lines (the message is dropped)."""
    ids = set()
    for line in output.splitlines():
        line = line.strip()
        for prefix in ("FAILED ", "ERROR "):
            if line.startswith(prefix):
                test_id = _node_id(line[len(prefix):])
                if test_id:
                    ids.add(test_id)
    return ids


_RESULT_LINE = re.compile(
    r"\b(?:\d+ (?:passed|failed|errors?|skipped|xfailed|xpassed|deselected)|no tests ran)\b.*\bin \d+(?:\.\d+)?s\b"
)


def _finished(exit_code: int, output: str) -> bool:
    """True when pytest ran to its result line with an exit code that means the ids can be trusted."""
    return exit_code in (0, 1, 5) and bool(_RESULT_LINE.search(output))


def _load_cached_failures(cache_dir: Path, base: str) -> set[str] | None:
    """Load cached base failures from JSON, return None if not cached."""
    if cache_dir is None:
        return None
    cache_file = cache_dir / f"{base}.json"
    if not cache_file.exists():
        return None
    try:
        import json
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return set(data)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        pass
    return None


def _save_cached_failures(cache_dir: Path, base: str, failures: set[str]) -> None:
    """Save base failures to JSON cache."""
    if cache_dir is None:
        return
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"{base}.json"
    import json
    cache_file.write_text(json.dumps(sorted(failures), indent=2), encoding="utf-8")


def regressions(
    workspace: Path,
    base: str,
    *,
    python: str,
    run: Callable[[list[str], Path], tuple[int, str]] | None = None,
    cache_dir: Path | None = None,
    workers: int = 0,
) -> GateResult:
    """Gate G3: detect new test failures compared to base."""
    runner = run or _default_runner
    
    # Build pytest command. --continue-on-collection-errors keeps the rest of the suite running
    # when a file cannot be imported; the error then shows up as an "ERROR <file>" line, which
    # _parse_failed_ids reads like any other failure id.
    pytest_args = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rfE",
                   "--continue-on-collection-errors"]
    if workers > 0:
        pytest_args.extend(["-n", str(workers)])

    # Run tests in workspace
    ws_exit_code, ws_output = runner(pytest_args, workspace)
    ws_failures = _parse_failed_ids(ws_output)

    if not _finished(ws_exit_code, ws_output):
        return GateResult(
            name="regressions", ok=False, outcome="unknown",
            detail=f"the suite ended without a result line (exit {ws_exit_code}): {ws_output.strip()[-1500:]}",
        )

    # Load or compute base failures, from the base exactly as it was (its own tests, not the step's)
    base_failures = _load_cached_failures(cache_dir, base) if cache_dir else None

    if base_failures is None:
        base_copy = _make_base_copy(workspace, base, overlay_tests=False)
        try:
            base_tree = base_copy / "base"
            base_pytest_args = _base_pytest_argv(python, workspace, base_tree, pytest_args[3:])
            base_exit_code, base_output = runner(base_pytest_args, base_tree)
        finally:
            _remove_tree(base_copy)
        if not _finished(base_exit_code, base_output):
            return GateResult(
                name="regressions", ok=False, outcome="unknown",
                detail=f"the suite on the base ended without a result line (exit {base_exit_code}): "
                       f"{base_output.strip()[-1500:]}",
            )
        base_failures = _parse_failed_ids(base_output)
        if cache_dir:
            _save_cached_failures(cache_dir, base, base_failures)

    # Find new failures (failing now but not on base). A collection error is an id with no "::";
    # it counts only when the base does not have it too.
    new_failures = ws_failures - base_failures

    if new_failures:
        # A test that fails once under load passes when run again. Re-run only the new failures,
        # once, and keep only the ones that fail again. More than 50 at once is not a flake.
        confirmed = new_failures
        flaky: set[str] = set()
        if len(new_failures) <= 50:
            rerun_args = list(pytest_args)
            if "-n" in rerun_args:  # drop the flag and its worker count
                drop = rerun_args.index("-n")
                del rerun_args[drop:drop + 2]
            rerun_args.extend(sorted(new_failures))
            rerun_code, rerun_output = runner(rerun_args, workspace)
            if _finished(rerun_code, rerun_output):
                rerun_failures = _parse_failed_ids(rerun_output)
                confirmed = {f for f in new_failures if f in rerun_failures}
                flaky = new_failures - confirmed

        if not confirmed:
            flaky_list = sorted(flaky)[:20]
            detail = f"regressions 0; flaky {len(flaky)} (failed once, passed on a second run): " + ", ".join(flaky_list)
            if len(flaky) > 20:
                detail += f" (and {len(flaky) - 20} more)"
            return GateResult(
                name="regressions",
                ok=True,
                outcome="flaky",
                detail=detail,
            )

        # List up to 20 confirmed failures
        failure_list = sorted(confirmed)[:20]
        detail = f"regressions {len(confirmed)}: " + ", ".join(failure_list)
        if len(confirmed) > 20:
            detail += f" (and {len(confirmed) - 20} more)"
        if flaky:
            flaky_list = sorted(flaky)[:20]
            detail += f"; flaky {len(flaky)}: " + ", ".join(flaky_list)
            if len(flaky) > 20:
                detail += f" (and {len(flaky) - 20} more)"
        if any("::" not in failure for failure in confirmed):
            detail = "collection error: " + detail
        return GateResult(
            name="regressions",
            ok=False,
            outcome="regressed",
            detail=detail
        )
    
    # No new failures
    return GateResult(
        name="regressions",
        ok=True,
        outcome="clean",
        detail="regressions 0"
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
    verified = _git(workspace, ["rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"], env=env) if base else None
    if verified is None or verified.returncode != 0:
        return [GateResult(
            name="gates", ok=False, outcome="no-base",
            detail=f"no base commit to compare with ({base or 'none recorded'}); the gates prove nothing without one",
        )]
    # Get changed files: git diff --name-only base + untracked
    diff_result = _git(workspace, ["diff", "--name-only", base], env=env)
    changed = [f for f in diff_result.stdout.strip().splitlines() if f] if diff_result.returncode == 0 else []

    untracked_result = _git(workspace, ["ls-files", "--others", "--exclude-standard"], env=env)
    untracked = [f for f in untracked_result.stdout.strip().splitlines() if f] if untracked_result.returncode == 0 else []

    all_changed = list(dict.fromkeys(changed + untracked))

    replaces = replaces_from(task)
    waiver = red_waiver(task)

    try:
        from .plan_gates_node import node_gate
        from .plan_gates_scope import scope_gate
        from .plan_gates_hollow import hollow_gate
        from .plan_gate_docs import doc_names
        red_result = (
            GateResult(name="red", ok=True, outcome="waived", detail="red gate waived by the step: " + waiver)
            if waiver
            else red_on_base(workspace, base, all_changed, python=python, run=run)
        )
        return [
            red_result,
            check_test_integrity(workspace, base, all_changed, replaces),
            regressions(workspace, base, python=python, run=run, cache_dir=cache_dir, workers=workers),
            lint_and_size(workspace, base, all_changed, python=python, run=run),
            node_gate(workspace, base, all_changed, run=run),
            scope_gate(all_changed, task),
            hollow_gate(workspace, base, all_changed),
            doc_names(workspace, base, all_changed),
        ]
    except BaseUnavailable as exc:
        return [GateResult(name="gates", ok=False, outcome="no-base", detail=str(exc))]


OVERSIZE_ALLOWANCE = 3


def lint_and_size(
    workspace: Path,
    base: str,
    changed: list[str],
    *,
    python: str,
    run: Callable[[list[str], Path], tuple[int, str]] | None = None,
) -> GateResult:
    """Gate G4: lint changed files and check for oversized files."""
    runner = run or _default_runner
    
    # Filter to .py files that still exist
    py_files = [f for f in changed if f.endswith(".py") and (workspace / f).exists()]
    
    # Run ruff check on changed .py files
    if py_files:
        argv = [python, "-m", "ruff", "check", *py_files]
        exit_code, output = runner(argv, workspace)
        
        if exit_code != 0:
            return GateResult(
                name="lint",
                ok=False,
                outcome="lint-errors",
                detail=output.strip(),
            )
    
    # Check for oversized files
    env = _git_env()
    oversized: list[str] = []
    
    for py_file in py_files:
        # Get line count at base
        base_result = _git(workspace, ["show", f"{base}:{py_file}"], env=env)
        if base_result.returncode != 0:
            # File didn't exist at base, skip
            continue
        
        base_lines = len(base_result.stdout.splitlines())
        
        # Only check files that were already over 2000 lines at base
        if base_lines <= 2000:
            continue
        
        # Count current lines
        current_lines = len((workspace / py_file).read_text(encoding="utf-8").splitlines())
        
        # Check net added lines
        net_added = current_lines - base_lines
        
        if net_added > OVERSIZE_ALLOWANCE:
            oversized.append(f"{py_file}: added {net_added} lines (was {base_lines} at base)")
    
    if oversized:
        return GateResult(
            name="lint",
            ok=False,
            outcome="oversized",
            detail="; ".join(oversized),
        )
    
    return GateResult(
        name="lint",
        ok=True,
        outcome="lint ok",
        detail="no lint errors, no oversized files",
    )


def default_gates(workspace: Path, base: str, task_body: str) -> list[GateResult]:
    """Run all plan gates for CLI invocations using the active interpreter."""
    import sys

    from .config import data_dir

    return run_gates(
        workspace,
        base,
        task_body,
        python=sys.executable,
        workers=16,
        cache_dir=data_dir({}) / "gate-cache",
    )


def default_precheck(until: str, workspace: Path) -> int:
    """Run the step's until command in the sandbox, the way the step's check runs it (bash -c)."""
    if not until:
        return 1
    code, _output = _default_runner(["bash", "-c", until], workspace, timeout=600)
    return code


def default_check(until: str, workspace: Path) -> tuple[int, str]:
    """Run the step's until command and return (exit_code, combined_output)."""
    if not until:
        return (1, "no check")
    return _default_runner(["bash", "-c", until], workspace, timeout=600)

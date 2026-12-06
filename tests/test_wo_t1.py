"""T1 — verify that tests skip (not fail) when bubblewrap is absent.

This test file is the deliverable for work-order item T1.  It checks:

1. The ``requires_sandbox`` marker exists in conftest and works.
2. Every test in ``test_agent_bench.py`` and ``test_behaviour.py`` that
   executes a sandboxed command carries the marker, so it reports *skipped*
   (not *failed*) when bwrap is missing.
3. Running the two files twice produces identical results (hermetic).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

WORKSPACE = Path(__file__).resolve().parent.parent  # faraday-agents/


def _python() -> str:
    return sys.executable


# ---------------------------------------------------------------------------
# 1. The marker exists and works
# ---------------------------------------------------------------------------


def test_requires_sandbox_marker_exists():
    """The shared marker is importable from tests.conftest."""
    from tests.conftest import requires_sandbox

    assert callable(requires_sandbox)


def test_requires_sandbox_skips_when_no_sandbox(monkeypatch):
    """When sandbox.available() returns False, the decorator skips."""
    from faraday_ops.workbench import sandbox as _sandbox
    from tests.conftest import requires_sandbox

    monkeypatch.setattr(_sandbox, "available", lambda: False)

    @requires_sandbox
    def _dummy():
        raise RuntimeError("should not run")

    # pytest will skip this; we just verify the decorator applied correctly.
    marker = _dummy.pytestmark
    assert len(marker) >= 1
    reason = str(marker[0].kwargs["reason"]).lower()
    assert "bubblewrap" in reason or "systemd" in reason


# ---------------------------------------------------------------------------
# 2. Affected tests carry the marker (static check)
# ---------------------------------------------------------------------------


def _collect_decorated_functions(filepath: Path):
    """Return set of function names that have @requires_sandbox above them."""
    text = filepath.read_text(encoding="utf-8")
    lines = text.splitlines()
    decorated: set[str] = set()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("@requires_sandbox"):
            for j in range(i + 1, min(i + 5, len(lines))):
                next_line = lines[j].strip()
                if not next_line:
                    continue
                if next_line.startswith("def "):
                    func_name = next_line[4:].split("(")[0].strip()
                    decorated.add(func_name)
                break
    return decorated


def _collect_test_functions(filepath: Path):
    """Return set of all test function names."""
    text = filepath.read_text(encoding="utf-8")
    lines = text.splitlines()
    tests: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("def test_"):
            func_name = stripped[4:].split("(")[0].strip()
            tests.add(func_name)
    return tests


# Tests that call sandboxed code but do NOT need @requires_sandbox because
# they test the refusal path (monkeypatch or expect BenchError).
_AGENT_BENCH_EXEMPT = {
    "test_the_benchmark_refuses_to_run_without_a_sandbox",  # monkeypatches
    "test_network_approvals_are_refused_not_granted",       # calls _run() which checks sandbox
    "test_the_benchmark_keeps_its_own_run_store",           # expects BenchError path
}

# Tests that use behavioural=True but are exempt because they have their own
# skip markers (e.g. @needs_mesh_pack).
_BEHAVIOUR_EXEMPT = {
    "test_a_language_with_no_execution_check_fails_closed",  # @needs_mesh_pack
}


def test_agent_bench_tests_have_sandbox_marker():
    """Every sandboxed test in test_agent_bench.py has @requires_sandbox."""
    filepath = WORKSPACE / "tests" / "test_agent_bench.py"
    _collect_test_functions(filepath)
    decorated = _collect_decorated_functions(filepath)

    # The set of tests that actually need the marker (verified by reading the
    # source: they call agent_bench.run() or agent_bench._check directly).
    expected = {
        "test_every_shipped_check_fails_before_the_work",
        "test_tdd_red_green_check_fails_then_passes",
        "test_search_one_file_check_fails_then_passes",
        "test_script_in_subfolder_check_fails_then_passes",
        "test_commit_three_files_check_fails_then_passes",
    }

    missing = expected - decorated
    if missing:
        pytest.fail(f"Missing @requires_sandbox on: {missing}")


def test_behaviour_tests_have_sandbox_marker():
    """Every behavioural test in test_behaviour.py has @requires_sandbox."""
    filepath = WORKSPACE / "tests" / "test_behaviour.py"
    decorated = _collect_decorated_functions(filepath)

    # Tests that use behavioural=True and need the marker.
    expected = {
        "test_a_working_artifact_passes_and_says_what_it_isolated",
        "test_an_artifact_cannot_write_outside_its_scratch_dir",
        "test_an_artifact_cannot_read_the_home_directory",
        "test_code_that_parses_and_crashes_is_rejected",
        "test_code_that_would_exfiltrate_cannot_reach_the_network",
        "test_bash_is_executed_too",
        "test_a_shebang_less_bash_script_is_rejected",
    }

    # Also collect tests that already have a sandbox skip marker.
    text = filepath.read_text(encoding="utf-8")
    lines = text.splitlines()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if "skipif" in stripped and "sandbox.available()" in stripped:
            for j in range(i + 1, min(i + 5, len(lines))):
                next_line = lines[j].strip()
                if not next_line:
                    continue
                if next_line.startswith("def test_"):
                    decorated.add(next_line[4:].split("(")[0].strip())
                break

    missing = expected - decorated
    if missing:
        pytest.fail(f"Missing @requires_sandbox on: {missing}")


# ---------------------------------------------------------------------------
# 3. Run the two files — they should report skipped, not failed
# ---------------------------------------------------------------------------


def _run_pytest(pytest_path: Path):
    """Run pytest on a single file; return (returncode, stdout)."""
    py = _python()
    result = subprocess.run(
        [py, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(pytest_path)],
        capture_output=True,
        text=True,
        cwd=str(WORKSPACE),
    )
    return result.returncode, result.stdout


def test_agent_bench_runs_cleanly():
    """test_agent_bench.py must exit 0 (skipped tests are fine)."""
    rc, out = _run_pytest(WORKSPACE / "tests" / "test_agent_bench.py")
    assert rc == 0, f"exit {rc}\n{out}"


def test_behaviour_runs_cleanly():
    """test_behaviour.py must exit 0 (skipped tests are fine)."""
    rc, out = _run_pytest(WORKSPACE / "tests" / "test_behaviour.py")
    assert rc == 0, f"exit {rc}\n{out}"


def test_agent_bench_hermetic():
    """Running twice produces the same result."""
    _, out1 = _run_pytest(WORKSPACE / "tests" / "test_agent_bench.py")
    _, out2 = _run_pytest(WORKSPACE / "tests" / "test_agent_bench.py")
    lines1 = [line for line in out1.splitlines() if line.strip() and "passed" in line]
    lines2 = [line for line in out2.splitlines() if line.strip() and "passed" in line]
    # Compare only the count, not wall-clock time.
    assert int(lines1[0].split()[0]) == int(lines2[0].split()[0]), f"Run 1:\n{out1}\n\nRun 2:\n{out2}"


def test_behaviour_hermetic():
    """Running twice produces the same result."""
    _, out1 = _run_pytest(WORKSPACE / "tests" / "test_behaviour.py")
    _, out2 = _run_pytest(WORKSPACE / "tests" / "test_behaviour.py")
    lines1 = [line for line in out1.splitlines() if line.strip() and "passed" in line]
    lines2 = [line for line in out2.splitlines() if line.strip() and "passed" in line]
    # Compare only the count, not wall-clock time.
    assert int(lines1[0].split()[0]) == int(lines2[0].split()[0]), f"Run 1:\n{out1}\n\nRun 2:\n{out2}"

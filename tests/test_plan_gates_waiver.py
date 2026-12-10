"""Tests for the red-gate waiver: a step's author may waive the red gate for a test-fixture-only change."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from faraday_ops.plan_gates import red_waiver, run_gates
from tests.test_plan_gates import _run


# red_waiver: reading the reason


def test_red_waiver_reads_the_reason():
    task = "Red: none - fixture-only change\nSome other line."
    assert red_waiver(task) == "fixture-only change"


def test_a_waiver_without_a_reason_waives_nothing():
    assert red_waiver("Red: none\n") == ""
    assert red_waiver("Red: none -\n") == ""


def test_no_waiver_line_gives_nothing():
    task = "Fix the add function.\nFiles: faraday_ops/plan_gates.py"
    assert red_waiver(task) == ""


# run_gates: the waiver replaces the red gate


def test_run_gates_uses_the_waiver(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), capture_output=True, check=True)

    pkg = repo / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "mod.py").write_text("def add(a, b):\n    return a + b\n")

    tests = repo / "tests"
    tests.mkdir()
    (tests / "test_mod.py").write_text("from pkg.mod import add\n\n\ndef test_add():\n    assert add(1, 1) == 2\n")

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=str(repo), capture_output=True, check=True)

    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True).stdout.strip()

    # The step changes only a passing test file (a fixture-only change)
    (tests / "test_mod.py").write_text("from pkg.mod import add\n\n\ndef test_add():\n    assert add(1, 1) == 2\n    assert add(2, 2) == 4\n")
    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", "step"], cwd=str(repo), capture_output=True, check=True)

    results = run_gates(repo, base, "Red: none - fixture-only change", python=sys.executable, run=_run, workers=0)
    red_results = [r for r in results if r.name == "red"]
    assert len(red_results) == 1
    assert red_results[0].ok is True
    assert red_results[0].outcome == "waived"
    assert "fixture-only change" in red_results[0].detail


def test_run_gates_without_a_waiver_still_finds_a_hollow_test(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), capture_output=True, check=True)

    pkg = repo / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "mod.py").write_text("def add(a, b):\n    return a + b\n")

    tests = repo / "tests"
    tests.mkdir()
    (tests / "test_mod.py").write_text("from pkg.mod import add\n\n\ndef test_add():\n    assert add(1, 1) == 2\n")

    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=str(repo), capture_output=True, check=True)

    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True).stdout.strip()

    # The step changes only a passing test file (a fixture-only change)
    (tests / "test_mod.py").write_text("from pkg.mod import add\n\n\ndef test_add():\n    assert add(1, 1) == 2\n    assert add(2, 2) == 4\n")
    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", "step"], cwd=str(repo), capture_output=True, check=True)

    results = run_gates(repo, base, "", python=sys.executable, run=_run, workers=0)
    red_results = [r for r in results if r.name == "red"]
    assert len(red_results) == 1
    assert red_results[0].outcome == "stale-or-hollow"
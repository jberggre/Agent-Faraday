"""Tests for C19/C20 fast test tier (`-m "not slow"`)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import tests.conftest as tests_conftest

REPO = Path(__file__).resolve().parents[1]


def test_slow_marker_is_registered() -> None:
    res = subprocess.run(
        [sys.executable, "-m", "pytest", "--markers"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, res.stderr
    assert any(line.startswith("@pytest.mark.slow:") for line in res.stdout.splitlines())


def test_fast_tier_skips_the_listed_slow_files() -> None:
    slow_files = getattr(tests_conftest, "SLOW_FILES", ())
    assert slow_files, "SLOW_FILES must list the slow test files"
    res = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-m", "not slow", "tests"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    collected = {
        line.split("::", 1)[0]
        for line in res.stdout.splitlines()
        if line.startswith("tests/") and "::" in line
    }
    leaked = sorted(set(slow_files) & collected)
    assert not leaked, f"slow files still collected in fast tier: {leaked}"

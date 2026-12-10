"""Tests for faraday_ops.plan_gates_node — the Node test gate for JavaScript changes."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops.plan_gates import run_gates
from faraday_ops.plan_gates_node import failed_node_tests, is_js, is_node_test, node_gate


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


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _repo(tmp_path: Path, files: dict[str, str]) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _write(repo, files)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    return repo, _git(repo, "rev-parse", "HEAD")


def _step(repo: Path, files: dict[str, str], delete: tuple[str, ...] = ()) -> None:
    _write(repo, files)
    for name in delete:
        (repo / name).unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "step")


def _changed(repo: Path, base: str) -> list[str]:
    return _git(repo, "diff", "--name-only", base).splitlines()


# Unit tests for helper functions


def test_failed_node_tests_reads_tap_names():
    """Parse TAP output to extract failing test names."""
    output = """
TAP version 13
# Subtest: adds two numbers
ok 1 - adds two numbers
# Subtest: subtracts two numbers
not ok 2 - subtracts two numbers
# Subtest: multiplies two numbers
not ok 3 - adds two numbers
# tests 3
# pass 1
# fail 2
"""
    result = failed_node_tests(output)
    assert result == {"adds two numbers", "subtracts two numbers"}


def test_is_js_detects_javascript_files():
    """is_js returns True for .js, .mjs, .cjs files."""
    assert is_js("app.js")
    assert is_js("app.mjs")
    assert is_js("app.cjs")
    assert not is_js("app.py")
    assert not is_js("app.txt")


def test_is_node_test_detects_node_test_files():
    """is_node_test returns True for .test.mjs and .test.js files."""
    assert is_node_test("app.test.mjs")
    assert is_node_test("app.test.js")
    assert not is_node_test("app.js")
    assert not is_node_test("app.mjs")
    assert not is_node_test("app.py")


# Integration tests for node_gate


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_python_only_step_skips_the_node_gate(tmp_path: Path):
    """A step that changes only Python files skips the node gate."""
    repo, base = _repo(tmp_path, {"pkg/mod.py": "def add(a, b):\n    return a + b\n"})
    _step(repo, {"pkg/mod.py": "def add(a, b):\n    return a - b\n"})
    changed = _changed(repo, base)

    result = node_gate(repo, base, changed, run=_run)

    assert result.ok is True
    assert result.outcome == "skipped"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_step_that_breaks_a_node_test_fails_the_node_gate(tmp_path: Path):
    """A step that breaks a Node test causes the gate to fail with regressions."""
    app_mjs = "export function add(a, b) {\n  return a + b;\n}\n"
    test_mjs = (
        "import { test } from 'node:test';\n"
        "import assert from 'node:assert';\n"
        "import { add } from '../app.mjs';\n\n"
        "test('adds two numbers', () => {\n"
        "  assert.strictEqual(add(1, 1), 2);\n"
        "});\n"
    )
    repo, base = _repo(tmp_path, {"web/app.mjs": app_mjs, "web/test/app.test.mjs": test_mjs})
    
    # Step breaks add() to subtract
    _step(repo, {"web/app.mjs": "export function add(a, b) {\n  return a - b;\n}\n"})
    changed = _changed(repo, base)

    result = node_gate(repo, base, changed, run=_run)

    assert result.ok is False
    assert result.outcome == "regressions"
    assert "adds two numbers" in result.detail


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_node_test_failing_on_base_does_not_block(tmp_path: Path):
    """A Node test that already fails on base does not block the gate."""
    app_mjs = "export function add(a, b) {\n  return a - b;\n}\n"  # Wrong on base
    test_mjs = (
        "import { test } from 'node:test';\n"
        "import assert from 'node:assert';\n"
        "import { add } from '../app.mjs';\n\n"
        "test('adds two numbers', () => {\n"
        "  assert.strictEqual(add(1, 1), 2);\n"
        "});\n"
    )
    repo, base = _repo(tmp_path, {"web/app.mjs": app_mjs, "web/test/app.test.mjs": test_mjs})
    
    # Step changes an unrelated .mjs file
    _step(repo, {"web/other.mjs": "export const value = 42;\n"})
    changed = _changed(repo, base)

    result = node_gate(repo, base, changed, run=_run)

    assert result.ok is True


def test_a_step_with_only_node_tests_is_node_only(tmp_path: Path):
    """A step that changes only Node test files gets outcome 'node-only'."""
    app_js = "export function add(a, b) {\n  return a + b;\n}\n"
    test_mjs = (
        "import { test } from 'node:test';\n"
        "import assert from 'node:assert';\n"
        "import { add } from '../app.js';\n\n"
        "test('adds two numbers', () => {\n"
        "  assert.strictEqual(add(1, 1), 2);\n"
        "});\n"
    )
    repo, base = _repo(tmp_path, {"web/app.js": app_js, "web/test/app.test.mjs": test_mjs})
    
    # Step changes only the test file (not the app.js file)
    _step(repo, {"web/test/app.test.mjs": test_mjs.replace("add(1, 1), 2", "add(1, 1), 3")})
    changed = _changed(repo, base)

    from faraday_ops.plan_gates import red_on_base
    result = red_on_base(repo, base, changed, python=sys.executable, run=_run)

    assert result.ok is True
    assert result.outcome == "node-only"


def test_run_gates_includes_the_node_gate(tmp_path: Path):
    """run_gates includes a result named 'node'."""
    repo, base = _repo(tmp_path, {"pkg/mod.py": "def add(a, b):\n    return a + b\n"})
    _step(repo, {"pkg/mod.py": "def add(a, b):\n    return a - b\n"})

    results = run_gates(repo, base, "", python=sys.executable, run=_run, workers=0)

    node_results = [r for r in results if r.name == "node"]
    assert len(node_results) == 1
    assert node_results[0].outcome == "skipped"
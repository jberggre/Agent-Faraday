"""Tests for faraday_ops.plan_gates_scope — the scope gate that compares what a step changed with what it was asked to touch."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from faraday_ops.plan_gates import run_gates
from faraday_ops.plan_gates_scope import files_from, scratch, scope_gate
from tests.test_plan_gates import _run


# files_from


def test_files_from_reads_paths_and_skips_words():
    task = "Files: faraday_ops/planrun.py, a new faraday_ops/plan_parse.py, tests/test_x.py (one test)."
    result = files_from(task)
    assert result is not None
    assert "faraday_ops/planrun.py" in result
    assert "faraday_ops/plan_parse.py" in result
    assert "tests/test_x.py" in result
    assert len(result) == 3


def test_files_from_is_none_without_a_files_line():
    task = "No files line here.\nJust some text."
    assert files_from(task) is None


# scope_gate: out-of-scope


def test_a_change_outside_the_files_list_is_out_of_scope():
    changed = ["faraday_ops/a.py", "faraday_ops/b.py"]
    task = "Files: faraday_ops/a.py"
    result = scope_gate(changed, task)
    assert result.ok is False
    assert result.outcome == "out-of-scope"
    assert "faraday_ops/b.py" in result.detail


def test_a_glob_in_the_files_list_matches():
    changed = ["tests/test_gateway_x.py"]
    task = "Files: tests/test_gateway*.py"
    result = scope_gate(changed, task)
    assert result.ok is True
    assert result.outcome == "in-scope"


# scope_gate: scratch files


def test_scratch_files_fail_even_without_a_files_list():
    changed = ["debug_report.py", "pkg/mod.py"]
    task = "No Files line."
    result = scope_gate(changed, task)
    assert result.ok is False
    assert result.outcome == "scratch-files"
    assert "debug_report.py" in result.detail


def test_no_files_line_and_no_scratch_is_no_list():
    changed = ["pkg/mod.py"]
    task = "No Files line."
    result = scope_gate(changed, task)
    assert result.ok is True
    assert result.outcome == "no-list"


# scratch helper


def test_scratch_detects_debug_prefix():
    assert scratch("debug_report.py") is True
    assert scratch("scratch_file.txt") is True
    assert scratch("tmp_output.json") is True
    assert scratch("pkg/mod.py") is False
    assert scratch("debug_report.py.orig") is True


# run_gates integration


def test_run_gates_includes_the_scope_gate(tmp_path: Path):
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
    
    # The step adds a debug file
    (repo / "debug_x.py").write_text("print('debug')\n")
    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", "step"], cwd=str(repo), capture_output=True, check=True)
    
    task = "Files: pkg/mod.py, tests/test_mod.py"
    results = run_gates(repo, base, task, python=sys.executable, run=_run, workers=0)
    
    scope_results = [r for r in results if r.name == "scope"]
    assert len(scope_results) == 1
    assert scope_results[0].ok is False
    assert scope_results[0].outcome == "scratch-files"
    assert "debug_x.py" in scope_results[0].detail

def test_a_rej_or_orig_file_in_a_subfolder_is_scratch():
    from faraday_ops.plan_gates_scope import scratch

    assert scratch("pkg/mod.py.rej") is True
    assert scratch("pkg/mod.py.orig") is True
    assert scratch("pkg/debug_x.py") is False


def test_a_dotted_path_in_the_files_list_keeps_its_dot():
    from faraday_ops.plan_gates_scope import files_from

    assert files_from("Files: .githooks/commit-msg, faraday_ops/a.py.") == [".githooks/commit-msg", "faraday_ops/a.py"]


def test_scope_gate_ignores_transient_cache_artifacts():
    result = scope_gate(
        ["public/styles.css", "tests/__pycache__/test_x.cpython-312.pyc", ".pytest_cache/README.md"],
        "Files: public/styles.css",
    )
    assert result.ok is True
    assert result.outcome == "in-scope"

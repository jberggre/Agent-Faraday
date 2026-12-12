"""Verify that importing faraday_ops.cli does not require Unix-only modules.

On Windows, termios, tty, pty, fcntl, resource and grp are not available.
These tests simulate that by blocking those modules in sys.modules before
any import, then checking that the key entry points still load cleanly.
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# The six Unix-only modules that must not be required at import time.
UNIX_ONLY = ("termios", "tty", "pty", "fcntl", "resource", "grp")

# Code that blocks those modules before any faraday_ops import happens.
BLOCK_CODE = (
    "import sys; "
    "[sys.modules.__setitem__(m, None) for m in "
    + repr(UNIX_ONLY)
    + "]"
)


def _run_subprocess(extra_code: str) -> subprocess.CompletedProcess[str]:
    """Run a fresh Python subprocess with Unix-only modules blocked."""
    code = BLOCK_CODE + "\n" + extra_code
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        timeout=60,
    )


def test_cli_imports_without_unix_modules():
    """import faraday_ops.cli must succeed even when Unix-only modules are blocked."""
    result = _run_subprocess("import faraday_ops.cli")
    assert result.returncode == 0, (
        f"faraday_ops.cli import failed:\n{result.stderr}"
    )


def test_help_runs_without_unix_modules():
    """faraday --help must exit 0 even when Unix-only modules are blocked."""
    result = _run_subprocess(
        "import runpy; sys.argv = ['faraday', '--help']; "
        "runpy.run_module('faraday_ops', run_name='__main__')"
    )
    assert result.returncode == 0, (
        f"faraday --help failed:\n{result.stderr}"
    )


def test_test_setup_imports_without_unix_modules():
    """tests/conftest.py must load cleanly even when Unix-only modules are blocked."""
    result = _run_subprocess(
        "import importlib.util; "
        "spec = importlib.util.spec_from_file_location('conftest', 'tests/conftest.py'); "
        "mod = importlib.util.module_from_spec(spec); "
        "spec.loader.exec_module(mod)"
    )
    assert result.returncode == 0, (
        f"tests/conftest.py import failed:\n{result.stderr}"
    )


def test_doctor_module_imports_without_unix_modules():
    """import faraday_ops.doctor must succeed even when Unix-only modules are blocked."""
    result = _run_subprocess("import faraday_ops.doctor")
    assert result.returncode == 0, (
        f"faraday_ops.doctor import failed:\n{result.stderr}"
    )


def test_preexec_limits_import_nothing():
    """The _limits function in parts.py must not contain any Import or ImportFrom nodes."""
    parts_path = REPO_ROOT / "faraday_ops" / "parts.py"
    source = parts_path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    # Find the _limits function
    limits_func = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_limits":
            limits_func = node
            break

    assert limits_func is not None, "_limits function not found in parts.py"

    # Check that the function body has no Import or ImportFrom
    for node in ast.walk(limits_func):
        assert not isinstance(node, (ast.Import, ast.ImportFrom)), (
            f"_limits function contains an import statement at line {node.lineno}"
        )
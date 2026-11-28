"""The CLI must start in a Python without numpy: the installed launcher runs `faraday --version`
with whatever interpreter it finds, and the eye's heavy parts load only when an eye is built."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _import_with_numpy_blocked(module: str) -> subprocess.CompletedProcess[str]:
    code = f"import sys; sys.modules['numpy'] = None; import {module}"
    return subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=60, check=False
    )


def test_importing_the_eye_runner_does_not_need_numpy() -> None:
    result = _import_with_numpy_blocked("faraday_ops.eye.run")
    assert result.returncode == 0, result.stderr[-600:]


def test_importing_the_cli_does_not_need_numpy() -> None:
    result = _import_with_numpy_blocked("faraday_ops.cli")
    assert result.returncode == 0, result.stderr[-600:]

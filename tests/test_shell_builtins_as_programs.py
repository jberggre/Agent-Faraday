"""macOS ships /usr/bin/cd, alias and umask as scripts that run the built-in in a throwaway shell.

They exist as programs but change nothing for the caller, so argv must still refuse them; only
built-ins that do their job as a separate process (kill, type) may run when a program exists.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from faraday_ops.workbench import tools as tools_mod
from tests.test_workbench_tools import context, workspace


def _program(folder: Path, name: str) -> None:
    path = folder / name
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.mark.parametrize("name", ["cd", "alias", "umask"])
def test_a_builtin_shipped_as_a_program_is_still_refused(tmp_path, monkeypatch, name):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _program(bin_dir, name)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    ctx = context(workspace(tmp_path))
    with pytest.raises(tools_mod.ToolError, match="script"):
        tools_mod._shell_argv(ctx, {"argv": [name, "sub"]})


def test_kill_runs_as_a_program_when_one_exists(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _program(bin_dir, "kill")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    ctx = context(workspace(tmp_path))
    assert tools_mod._shell_argv(ctx, {"argv": ["kill", "-0", "1"]})[0] == "kill"

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from faraday_ops import session
from faraday_ops.workbench import tools


def _ctx(tmp_path: Path) -> tools.ToolContext:
    return tools.ToolContext(tmp_path, session.Session(perms="manual"))


def test_cache_dirs_are_outside_the_workspace(tmp_path: Path) -> None:
    env = tools._shell_env(_ctx(tmp_path))
    assert env["HOME"] == str(tmp_path)
    for name in ("XDG_CACHE_HOME", "MPLCONFIGDIR"):
        assert not Path(env[name]).is_relative_to(tmp_path)


def test_cache_dir_is_under_the_temp_folder(tmp_path: Path) -> None:
    env = tools._shell_env(_ctx(tmp_path))
    assert env["XDG_CACHE_HOME"].startswith(tempfile.gettempdir())


def test_a_command_that_writes_a_cache_leaves_the_workspace_clean(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Keep the probe out of the real /tmp too.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path_factory.mktemp("scratch")))
    ctx = _ctx(tmp_path)
    result = tools._run_argv(
        ctx, ["sh", "-c", 'mkdir -p "$XDG_CACHE_HOME/probe" && echo x > "$XDG_CACHE_HOME/probe/x"']
    )
    assert result.ok, result.error
    assert not (tmp_path / ".cache").exists()

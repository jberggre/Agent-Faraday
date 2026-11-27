"""The HUD's pulse socket lives in a private per-user directory, not /tmp."""

from __future__ import annotations

import stat

from faraday_ops import state


def test_default_is_under_the_runtime_dir_with_a_private_parent(tmp_path, monkeypatch):
    monkeypatch.delenv(state.SOCKET_ENV, raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    path = state.socket_path()
    assert path == str(tmp_path / "faraday" / "nebula.sock")
    mode = stat.S_IMODE((tmp_path / "faraday").stat().st_mode)
    assert mode == 0o700, oct(mode)


def test_without_any_runtime_dir_it_falls_back_to_the_home_dir(tmp_path, monkeypatch):
    monkeypatch.delenv(state.SOCKET_ENV, raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(state, "_login_runtime_dir", lambda: None)
    monkeypatch.setenv("HOME", str(tmp_path))
    path = state.socket_path()
    assert path == str(tmp_path / ".faraday" / "run" / "nebula.sock")


def test_the_env_and_an_explicit_path_still_win(tmp_path, monkeypatch):
    monkeypatch.setenv(state.SOCKET_ENV, str(tmp_path / "env.sock"))
    assert state.socket_path() == str(tmp_path / "env.sock")
    assert state.socket_path(tmp_path / "x.sock") == str(tmp_path / "x.sock")


def test_the_shared_tmp_path_is_gone(monkeypatch):
    monkeypatch.delenv(state.SOCKET_ENV, raising=False)
    assert "/tmp/faraday_nebula.sock" not in state.socket_path()

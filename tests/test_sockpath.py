"""Socket paths must fit the macOS sockaddr_un limit."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from faraday_ops import paths, sockpath, state
from faraday_ops.workbench.egress_proxy import EgressProxy
from faraday_ops.workbench.egress_rules import policy


def _over_limit(base: Path, leaf: str = "a.sock") -> Path:
    candidate = base
    while len(os.fsencode(str(candidate / leaf))) <= sockpath.MAX_BYTES:
        candidate = candidate / ("deep-" + "x" * 24)
    return candidate


def _use_socket_dir(monkeypatch: pytest.MonkeyPatch, folder: Path) -> Path:
    """Point FARADAY_SOCKET_DIR at a short path under /tmp so the fitted path fits."""
    import tempfile
    short = Path(tempfile.mkdtemp(prefix="faraday-sock-", dir="/tmp"))
    monkeypatch.setenv("FARADAY_SOCKET_DIR", str(short))
    return short


def test_short_path_is_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "a.sock"
    assert sockpath.fit(path) == path


def test_long_path_moves_to_the_socket_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    long_path = _over_limit(tmp_path) / "a.sock"
    socket_dir = _use_socket_dir(monkeypatch, tmp_path / "sockets")

    fitted = sockpath.fit(long_path)

    assert fitted != long_path
    assert fitted.parent == socket_dir.resolve()
    assert len(os.fsencode(str(fitted))) <= sockpath.MAX_BYTES
    assert fitted.name.endswith("a.sock")


def test_same_folder_gives_same_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = _over_limit(tmp_path)
    parent.mkdir(parents=True, exist_ok=True)
    _use_socket_dir(monkeypatch, tmp_path / "sockets")

    first = sockpath.fit(parent / "a.sock")
    second = sockpath.fit(parent / "b.sock")

    assert first.name.split("-", 1)[0] == second.name.split("-", 1)[0]


def test_different_folders_differ(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_socket_dir(monkeypatch, tmp_path / "sockets")
    first = sockpath.fit(_over_limit(tmp_path / "one") / "a.sock")
    second = sockpath.fit(_over_limit(tmp_path / "two") / "a.sock")

    assert first.name.split("-", 1)[0] != second.name.split("-", 1)[0]


def test_socket_dir_is_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    socket_dir = _use_socket_dir(monkeypatch, tmp_path / "private")
    sockpath.fit(_over_limit(tmp_path) / "a.sock")

    assert socket_dir.stat().st_mode & 0o777 == 0o700


def test_refuses_a_shared_socket_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    socket_dir = _use_socket_dir(monkeypatch, tmp_path / "shared")
    socket_dir.chmod(0o777)

    with pytest.raises(sockpath.SocketPathError):
        sockpath.fit(_over_limit(tmp_path) / "a.sock")


def test_control_socket_path_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_socket_dir(monkeypatch, tmp_path / "sockets")
    long_path = _over_limit(tmp_path) / "control.sock"

    fitted = paths.control_socket_path(long_path)

    assert len(os.fsencode(str(fitted))) <= sockpath.MAX_BYTES


def test_state_socket_path_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_socket_dir(monkeypatch, tmp_path / "sockets")
    long_path = _over_limit(tmp_path) / "nebula.sock"
    monkeypatch.setenv("FARADAY_HUD_SOCKET", str(long_path))

    fitted = state.socket_path()

    assert len(os.fsencode(fitted)) <= sockpath.MAX_BYTES


def test_egress_proxy_starts_in_a_long_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_socket_dir(monkeypatch, tmp_path / "sockets")
    folder = _over_limit(tmp_path, leaf="proxy.sock")
    folder.mkdir(parents=True, exist_ok=True)
    proxy = EgressProxy("long-sock", policy(["example.com"]), folder)

    sock_path = proxy.start()
    try:
        assert len(os.fsencode(str(sock_path))) <= sockpath.MAX_BYTES
        assert sock_path.exists()
    finally:
        proxy.stop()

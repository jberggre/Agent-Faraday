"""Socket paths must fit the macOS sockaddr_un limit."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

import pytest

from faraday_ops import paths, sockpath, state
from faraday_ops.workbench.egress_proxy import EgressProxy
from faraday_ops.workbench.egress_rules import EgressError, policy

_SHORT_DIRS: list[Path] = []


@pytest.fixture(autouse=True)
def _remove_short_socket_dirs():
    yield
    while _SHORT_DIRS:
        shutil.rmtree(_SHORT_DIRS.pop(), ignore_errors=True)


def _over_limit(base: Path, leaf: str = "a.sock") -> Path:
    candidate = base
    limit = sockpath._max_bytes()
    while len(os.fsencode(str(candidate / leaf))) <= limit:
        candidate = candidate / ("deep-" + "x" * 24)
    return candidate


def _use_socket_dir(monkeypatch: pytest.MonkeyPatch, folder: Path) -> Path:
    """Point FARADAY_SOCKET_DIR at a short path under /tmp so the fitted path fits."""
    short = Path(tempfile.mkdtemp(prefix="faraday-sock-", dir="/tmp"))
    _SHORT_DIRS.append(short)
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
    assert len(os.fsencode(str(fitted))) <= sockpath._max_bytes()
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

    assert len(os.fsencode(str(fitted))) <= sockpath._max_bytes()


def test_state_socket_path_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_socket_dir(monkeypatch, tmp_path / "sockets")
    long_path = _over_limit(tmp_path) / "nebula.sock"
    monkeypatch.setenv("FARADAY_HUD_SOCKET", str(long_path))

    fitted = state.socket_path()

    assert len(os.fsencode(fitted)) <= sockpath._max_bytes()


def test_egress_proxy_starts_in_a_long_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_socket_dir(monkeypatch, tmp_path / "sockets")
    folder = _over_limit(tmp_path, leaf="proxy.sock")
    folder.mkdir(parents=True, exist_ok=True)
    proxy = EgressProxy("long-sock", policy(["example.com"]), folder)

    sock_path = proxy.start()
    try:
        assert len(os.fsencode(str(sock_path))) <= sockpath._max_bytes()
        assert sock_path.exists()
    finally:
        proxy.stop()


def test_client_dials_the_fitted_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """For an explicit socket path longer than the limit, client and server use the same fitted path."""
    _use_socket_dir(monkeypatch, tmp_path / "sockets")
    long_path = _over_limit(tmp_path) / "control.sock"
    
    # Create a token file so WorkbenchClient can initialize
    token_file = tmp_path / "token"
    token_file.write_text("test-token")

    from faraday_ops.workbench.client import WorkbenchClient

    # The client should fit the path
    client = WorkbenchClient(socket_path=str(long_path), token_path=str(token_file))
    fitted_client = client.socket_path

    # The server should fit the same path
    # We can't easily instantiate ControlServer without a full setup, but we can check
    # that sockpath.fit produces the same result
    fitted_expected = sockpath.fit(long_path)

    assert fitted_client == fitted_expected


def test_socket_dir_refuses_a_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """socket_dir() raises OSError and creates nothing when the folder is a symlink."""
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    symlink_dir = tmp_path / "symlink"
    symlink_dir.symlink_to(real_dir)

    monkeypatch.setenv("FARADAY_SOCKET_DIR", str(symlink_dir))

    with pytest.raises(sockpath.SocketPathError):
        sockpath.socket_dir()

    # Nothing should have been created in the symlink target
    assert not any(real_dir.iterdir())


def test_egress_proxy_gets_its_own_private_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proxy socket is <socket_dir>/<hash>/proxy.sock with mode 0700."""
    _use_socket_dir(monkeypatch, tmp_path / "sockets")
    folder = _over_limit(tmp_path, leaf="proxy.sock")
    folder.mkdir(parents=True, exist_ok=True)
    proxy = EgressProxy("test-proxy", policy(["example.com"]), folder)

    sock_path = proxy.start()
    try:
        # The socket should be in a private folder under socket_dir
        assert sock_path.parent.parent == sockpath.socket_dir()
        # The folder should be mode 0700
        assert sock_path.parent.stat().st_mode & 0o777 == 0o700
    finally:
        proxy.stop()


def _path_of(length: int) -> str:
    leaf = "/s.sock"
    return "/" + "d" * (length - 1 - len(leaf)) + leaf


def test_the_limit_is_per_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """fit keeps a 107-byte path on linux and moves a 108-byte one; 103 and 104 on darwin."""
    socket_dir = _use_socket_dir(monkeypatch, tmp_path / "sockets").resolve()
    for platform, kept in (("linux", 107), ("darwin", 103)):
        monkeypatch.setattr(sys, "platform", platform)
        assert len(_path_of(kept)) == kept
        assert sockpath.fit(_path_of(kept)) == Path(_path_of(kept))
        moved = sockpath.fit(_path_of(kept + 1))
        assert moved.parent == socket_dir
        assert moved.name.endswith("-s.sock")


def test_a_name_too_long_to_move_is_refused_not_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cutting names would let two sockets in one folder share a path, so fit refuses instead."""
    _use_socket_dir(monkeypatch, tmp_path / "sockets")
    with pytest.raises(sockpath.SocketPathError):
        sockpath.fit(tmp_path / ("n" * 120 + ".sock"))


def _private_name(folder: Path) -> str:
    return hashlib.sha256(str(folder.resolve()).encode("utf-8")).hexdigest()[:12]


def test_egress_proxy_refuses_a_symlink_at_its_private_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    socket_dir = _use_socket_dir(monkeypatch, tmp_path / "sockets")
    folder = _over_limit(tmp_path, leaf="proxy.sock")
    folder.mkdir(parents=True, exist_ok=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    elsewhere.chmod(0o755)
    (socket_dir / _private_name(folder)).symlink_to(elsewhere)

    with pytest.raises(EgressError):
        EgressProxy("r-link", policy(["example.com"]), folder).start()

    assert stat.S_IMODE(elsewhere.stat().st_mode) == 0o755
    assert list(elsewhere.iterdir()) == []


def test_egress_proxy_leaves_the_socket_dir_mode_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    socket_dir = _use_socket_dir(monkeypatch, tmp_path / "sockets")
    socket_dir.chmod(0o755)
    folder = _over_limit(tmp_path, leaf="proxy.sock")
    folder.mkdir(parents=True, exist_ok=True)
    proxy = EgressProxy("r-mode", policy(["example.com"]), folder)

    sock = proxy.start()
    try:
        assert sock.name == "proxy.sock"
        assert sock.parent.name == _private_name(folder)
        assert sock.parent.parent == sockpath.socket_dir()
        assert stat.S_IMODE(sock.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(socket_dir.stat().st_mode) == 0o755
    finally:
        proxy.stop()
    assert not sock.parent.exists()

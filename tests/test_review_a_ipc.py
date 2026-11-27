"""Review 2026-11-26 A12/A13: local IPC listeners do not clobber each other."""
from __future__ import annotations

import socket

import pytest

from faraday_ops import eye_mood, state
from faraday_ops.dashboard import ipc
from faraday_ops.eye_listen import PulseListener


def _connects(path) -> bool:
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.connect(str(path))
        return True
    except OSError:
        return False
    finally:
        probe.close()


# -- dashboard IPC ---------------------------------------------------------
def test_a_second_dashboard_refuses_a_live_socket(tmp_path):
    target = tmp_path / "harness.sock"
    first = ipc.Listener(lambda _p: None, path=target)
    first.bind()
    try:
        second = ipc.Listener(lambda _p: None, path=target)
        with pytest.raises(ipc.IpcError):
            second.bind()
        assert _connects(target)  # the first dashboard still hears
        second.close()
        assert _connects(target)  # and the refused one did not unlink it on close
    finally:
        first.close()


def test_a_stale_dashboard_socket_is_replaced(tmp_path):
    target = tmp_path / "harness.sock"
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(target))
    dead.close()  # a crashed dashboard leaves the file behind
    fresh = ipc.Listener(lambda _p: None, path=target)
    fresh.bind()
    try:
        assert _connects(target)
    finally:
        fresh.close()
    assert not target.exists()


def test_close_does_not_unlink_a_socket_that_is_no_longer_ours(tmp_path):
    target = tmp_path / "harness.sock"
    old = ipc.Listener(lambda _p: None, path=target)
    old.bind()
    old.stop()  # the socket file stays behind, as a crash would leave it
    survivor = ipc.Listener(lambda _p: None, path=target)
    survivor.bind()
    try:
        old.close()
        assert _connects(target)
    finally:
        survivor.close()


# -- eye pulse listener ----------------------------------------------------
def test_a_second_eye_refuses_a_live_pulse_socket(tmp_path, monkeypatch):
    monkeypatch.delenv(state.TRANSPORT_ENV, raising=False)
    path = tmp_path / "nebula.sock"
    first = PulseListener(eye_mood.MoodBoard(), ("unix", str(path)))
    assert first.start()
    try:
        second = PulseListener(eye_mood.MoodBoard(), ("unix", str(path)))
        assert second.start() is False
        second.close()
        assert _connects(path)
    finally:
        first.close()


def test_an_eye_close_leaves_a_successor_socket_alone(tmp_path, monkeypatch):
    monkeypatch.delenv(state.TRANSPORT_ENV, raising=False)
    path = tmp_path / "nebula.sock"
    old = PulseListener(eye_mood.MoodBoard(), ("unix", str(path)))
    assert old.start()
    old._server.close()  # crashed: the file stays, nothing listens
    old._server = None
    survivor = PulseListener(eye_mood.MoodBoard(), ("unix", str(path)))
    assert survivor.start()
    try:
        old.close()
        assert _connects(path)
    finally:
        survivor.close()


# -- dashboard publishing --------------------------------------------------
def test_the_dashboard_does_not_publish_its_own_snapshot_to_itself(monkeypatch):
    from faraday_ops import state_view
    from faraday_ops.dashboard import app

    published: list[dict] = []
    monkeypatch.setattr(state_view, "write_socket", published.append)
    instance = app.NexusDashboard({"daemon": {}, "models": {}, "offload": {}})
    applied: list[dict] = []
    monkeypatch.setattr(instance, "_apply", applied.append)
    instance._apply_and_mark({"x": 1})
    assert applied == [{"x": 1}]
    assert published == []

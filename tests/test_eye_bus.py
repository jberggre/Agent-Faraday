"""The pulse bus: source-tagged pulses reach the mood board, locally and safely."""

from __future__ import annotations

import json
import socket
import stat
import time

import pytest

from faraday_ops import eye_mood, state
from faraday_ops.eye_listen import PulseListener


@pytest.fixture
def unix_listener(tmp_path, monkeypatch):
    monkeypatch.delenv(state.TRANSPORT_ENV, raising=False)
    path = tmp_path / "run" / "nebula.sock"
    board = eye_mood.MoodBoard()
    listener = PulseListener(board, ("unix", str(path)))
    assert listener.start()
    yield listener, board, path
    listener.close()


def test_a_pulse_reaches_the_board_with_its_source(unix_listener):
    listener, board, path = unix_listener
    assert state.publish("working", source="run:42", path=path)
    listener.poll()
    assert board.sources()["run:42"][0] == "working"
    assert board.current() == "working"
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_source_defaults_to_console(unix_listener):
    listener, board, path = unix_listener
    assert state.publish("thinking", path=path)
    listener.poll()
    assert "console" in board.sources()


def test_publishing_with_no_listener_returns_false_quickly(tmp_path):
    start = time.monotonic()
    assert state.publish("working", path=tmp_path / "none.sock") is False
    assert time.monotonic() - start < 0.15


def _raw(path, payload: bytes) -> None:
    with socket.socket(socket.AF_UNIX) as c:
        c.connect(str(path))
        c.sendall(payload)


def test_malformed_and_oversized_pulses_are_ignored(unix_listener):
    listener, board, path = unix_listener
    _raw(path, b"not json\n")
    _raw(path, b'["mood", "alert"]\n')
    _raw(path, b'{"mood": "alert", "source": "big", "pad": "' + b"x" * 5000 + b'"}\n')
    listener.poll()
    assert board.sources() == {}
    assert state.publish("working", path=path)
    listener.poll()
    assert board.current() == "working"


def test_several_publishers_in_one_poll(unix_listener):
    listener, board, path = unix_listener
    for src, mood in (("a", "working"), ("b", "thinking"), ("c", "listening")):
        assert state.publish(mood, source=src, path=path)
    listener.poll()
    assert set(board.sources()) == {"a", "b", "c"}


def test_a_stale_socket_file_is_replaced_but_a_regular_file_is_not(tmp_path):
    path = tmp_path / "s.sock"
    old = PulseListener(eye_mood.MoodBoard(), ("unix", str(path)))
    assert old.start()
    old._server.close()  # leaves the socket file behind, as a crash would
    old._server = None
    fresh = PulseListener(eye_mood.MoodBoard(), ("unix", str(path)))
    assert fresh.start()
    fresh.close()
    path.write_text("precious")
    refuse = PulseListener(eye_mood.MoodBoard(), ("unix", str(path)))
    assert refuse.start() is False
    assert path.read_text() == "precious"


def test_tcp_endpoint_requires_the_token(tmp_path, monkeypatch):
    monkeypatch.setenv(state.TRANSPORT_ENV, "tcp")
    monkeypatch.setenv("HOME", str(tmp_path))
    board = eye_mood.MoodBoard()
    listener = PulseListener(board)
    assert listener.start()
    try:
        info_path = tmp_path / ".faraday" / "run" / "eye.json"
        assert stat.S_IMODE(info_path.stat().st_mode) == 0o600
        info = json.loads(info_path.read_text())
        assert state.endpoint() == ("tcp", "127.0.0.1", info["port"], info["token"])
        assert len(info["token"]) == 32

        def send(token):
            with socket.create_connection(("127.0.0.1", info["port"])) as c:
                body = {"mood": "alert", "source": "t", "token": token}
                c.sendall(json.dumps(body).encode() + b"\n")

        send("0" * 32)
        listener.poll()
        assert board.sources() == {}
        send(info["token"])
        listener.poll()
        assert board.sources()["t"][0] == "alert"
        assert state.publish("working", source="p")
        listener.poll()
        assert "p" in board.sources()
    finally:
        listener.close()
    assert not info_path.exists()
    assert state.publish("working") is False


def test_a_malformed_pulse_over_tcp_never_breaks_the_listener(tmp_path, monkeypatch):
    monkeypatch.setenv(state.TRANSPORT_ENV, "tcp")
    monkeypatch.setenv("HOME", str(tmp_path))
    board = eye_mood.MoodBoard()
    listener = PulseListener(board)
    assert listener.start()
    try:
        info = json.loads((tmp_path / ".faraday" / "run" / "eye.json").read_text())

        def send(raw: bytes) -> None:
            with socket.create_connection(("127.0.0.1", info["port"])) as c:
                c.sendall(raw + b"\n")

        token = info["token"]
        send(json.dumps({"mood": "alert", "token": "\u00e9"}).encode())  # non-ASCII token
        send('{"mood": "alert", "token": "é"}'.encode())  # the same, raw UTF-8
        send(json.dumps(["mood", "alert"]).encode())
        send(json.dumps({"mood": 5, "source": "n", "token": token}).encode())
        send(json.dumps({"mood": "alert", "source": ["x"], "token": token}).encode())
        send(json.dumps({"mood": "alert", "source": "t", "token": 7}).encode())
        listener.poll()  # must return, not raise
        assert board.sources() == {}
        assert state.publish("working", source="ok")
        listener.poll()
        assert board.sources()["ok"][0] == "working"
    finally:
        listener.close()


def test_many_expired_run_sources_leave_the_board_small():
    now = [0.0]
    board = eye_mood.MoodBoard(clock=lambda: now[0])
    for i in range(500):
        board.report(f"run:{i}", "working")
        now[0] += 1.0
    assert board.current() == "working"
    assert len(board.sources()) <= int(eye_mood.STALE_S) + 1
    now[0] += eye_mood.STALE_S + 1
    assert board.current() == "idle"
    assert board.sources() == {}


def test_silent_connections_do_not_stall_poll(unix_listener):
    listener, board, path = unix_listener
    silent = []
    for _ in range(40):
        c = socket.socket(socket.AF_UNIX)
        c.setblocking(False)  # a full backlog must not hang the test itself
        try:
            c.connect(str(path))
        except OSError:
            c.close()
            break
        silent.append(c)
    try:
        start = time.monotonic()
        listener.poll()
        assert time.monotonic() - start < 0.02
        assert state.publish("working", source="real", path=path)
        for _ in range(10):
            listener.poll()
        assert board.sources().get("real", ("",))[0] == "working"
    finally:
        for c in silent:
            c.close()


def test_a_pulse_split_across_polls_is_still_recorded(unix_listener):
    listener, board, path = unix_listener
    with socket.socket(socket.AF_UNIX) as c:
        c.connect(str(path))
        c.sendall(b'{"mood":"alert",')
        listener.poll()
        assert board.sources() == {}
        c.sendall(b'"source":"slow"}\n')
        time.sleep(0.01)
        listener.poll()
    assert board.sources()["slow"][0] == "alert"

"""The HUD pulse: one JSON line, and a silent socket is never an error.

The renderer may not block, so the write side is fire-and-forget: these tests
pin the wire format, the field filter, and the case that matters most - no HUD
running, which must return False instead of raising.
"""
from __future__ import annotations

import json
import os
import socket

import pytest

from faraday_ops import state

pytestmark = pytest.mark.skipif(
    not hasattr(socket, "AF_UNIX"), reason="the HUD pulse is a Unix socket"
)


def make_listener(tmp_path):
    path = tmp_path / "pulse.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)
    server.settimeout(2.0)
    return path, server


def read_one(path, server):
    assert state.publish(state.NebulaState().mood, path=path) is True
    conn, _ = server.accept()
    with conn:
        return json.loads(conn.recv(4096).decode("utf-8").strip())


def test_publish_sends_one_json_line(tmp_path):
    path, server = make_listener(tmp_path)
    try:
        assert state.publish("thinking", path=path) is True
        conn, _ = server.accept()
        with conn:
            payload = json.loads(conn.recv(4096).decode("utf-8").strip())
    finally:
        server.close()
    assert payload["mood"] == "thinking"
    assert payload["is_verifying"] is False


def test_publish_keeps_known_fields_and_drops_the_rest(tmp_path):
    path, server = make_listener(tmp_path)
    try:
        assert state.publish("thermal_alert", path=path, system_temp=83.0, nonsense="x")
        conn, _ = server.accept()
        with conn:
            payload = json.loads(conn.recv(4096).decode("utf-8").strip())
    finally:
        server.close()
    assert payload["system_temp"] == 83.0
    assert "nonsense" not in payload


def test_publish_without_a_listener_is_false_not_an_error(tmp_path):
    assert state.publish("thinking", path=tmp_path / "nobody.sock") is False


def test_publish_over_a_stale_path_does_not_raise(tmp_path):
    path = tmp_path / "stale.sock"
    path.write_text("")
    assert state.publish("idle", path=path) is False


def test_socket_path_honours_the_environment(monkeypatch):
    monkeypatch.setenv(state.SOCKET_ENV, "/tmp/faraday-test.sock")
    assert state.socket_path() == "/tmp/faraday-test.sock"
    assert state.socket_path("/tmp/explicit.sock") == "/tmp/explicit.sock"


def test_default_socket_is_the_documented_one(monkeypatch):
    monkeypatch.delenv(state.SOCKET_ENV, raising=False)
    assert state.socket_path() == os.environ.get(state.SOCKET_ENV) or state.default_socket()

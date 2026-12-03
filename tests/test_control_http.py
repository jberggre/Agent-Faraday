from __future__ import annotations

import http.client
import json
import socket
import threading
from pathlib import Path

import pytest

from faraday_ops import paths
from faraday_ops.control import server as control_server


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float = 5.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self.unix_path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def _start(tmp_path: Path):
    socket_path = tmp_path / "control.sock"
    token_path = tmp_path / "control.token"
    server = control_server.make_server(
        {},
        socket_path=socket_path,
        token_path=token_path,
        snapshot_fn=lambda _cfg: {"ok": True, "kind": "snapshot"},
        interval=1.0,
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    return server, socket_path, token_path, thread


def _request(
    path: Path,
    route: str,
    token: str = "",
    method: str = "GET",
    body: str | None = None,
):
    conn = UnixHTTPConnection(path)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, route, body=body, headers=headers)
    response = conn.getresponse()
    body = response.read().decode("utf-8")
    status = response.status
    conn.close()
    return status, body


def test_control_token_is_private_and_stable(tmp_path: Path) -> None:
    token_path = tmp_path / "control.token"
    first = control_server.ensure_token(token_path)
    second = control_server.ensure_token(token_path)
    assert first == second
    assert len(first) >= 40
    assert token_path.stat().st_mode & 0o777 == 0o600


def test_an_unreadable_token_is_not_replaced(tmp_path: Path, monkeypatch) -> None:
    token_path = tmp_path / "control.token"
    token_path.write_text("keeper-token\n", encoding="utf-8")
    original = Path.read_text

    def unreadable(self: Path, *args: object, **kwargs: object) -> str:
        if self == token_path:
            raise PermissionError(13, "Permission denied", str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unreadable)
    with pytest.raises(control_server.TokenError, match="refusing to replace"):
        control_server.ensure_token(token_path)
    # The token a running service is handing out is still there.
    assert original(token_path, encoding="utf-8").strip() == "keeper-token"


def test_control_paths_honor_the_service_unit_environment(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv(paths.CONTROL_SOCKET_ENV, str(tmp_path / "custom.sock"))
    monkeypatch.setenv(paths.CONTROL_TOKEN_ENV, str(tmp_path / "custom.token"))
    assert paths.control_socket_path() == tmp_path / "custom.sock"
    assert paths.control_token_path() == tmp_path / "custom.token"


def test_control_requires_bearer_and_serves_snapshot(tmp_path: Path) -> None:
    server, socket_path, token_path, thread = _start(tmp_path)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, _ = _request(socket_path, "/v1/snapshot")
        assert status == 401
        status, body = _request(socket_path, "/v1/snapshot", token)
        assert status == 200
        assert json.loads(body)["kind"] == "snapshot"
        status, body = _request(socket_path, "/v1/health", token)
        assert status == 200
        assert json.loads(body)["ok"] is True
        status, _ = _request(socket_path, "/v1/snapshot", token, method="POST")
        assert status == 405
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_control_event_buffer_replays_after_id(tmp_path: Path) -> None:
    server, _socket_path, _token_path, thread = _start(tmp_path)
    try:
        first_id, first_body = server.publish_snapshot()
        second_id, second_body = server.publish_snapshot()
        assert first_id < second_id
        replayed = server.events_since(first_id)
        assert replayed == [(second_id, second_body)]
        assert first_body
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_an_event_id_ahead_of_a_restarted_sequence_gets_the_latest_snapshot(
    tmp_path: Path,
) -> None:
    server, _socket_path, _token_path, thread = _start(tmp_path)
    try:
        first_id, first_body = server.publish_snapshot()
        # This is what EventSource sends after the control service restarted:
        # its remembered ID is far ahead of the new process's sequence.
        latest = server.wait_for_events(first_id + 100, timeout=0.01)
        assert latest == [(first_id, first_body)]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_control_post_routes_validate_auth_and_yolo(tmp_path: Path) -> None:
    server, socket_path, token_path, thread = _start(tmp_path)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, _ = _request(
            socket_path,
            "/v1/chat",
            method="POST",
            body=json.dumps({"message": "hi"}),
        )
        assert status == 401

        status, body = _request(
            socket_path,
            "/v1/chat",
            token,
            method="POST",
            body=json.dumps({"message": "hi", "perms": "yolo"}),
        )
        assert status == 400
        assert "yolo" in body

        status, body = _request(
            socket_path,
            "/v1/actions/preview",
            token,
            method="POST",
            body=json.dumps({"action": "tunnel.restart"}),
        )
        assert status == 200
        assert json.loads(body)["confirm"] == "RESTART TUNNEL"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_control_chat_stream_route_is_ndjson_and_refuses_yolo(tmp_path: Path) -> None:
    server, socket_path, token_path, thread = _start(tmp_path)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, body = _request(
            socket_path,
            "/v1/chat/stream",
            token,
            method="POST",
            body=json.dumps({"message": "/help"}),
        )
        assert status == 200
        events = [json.loads(line) for line in body.splitlines() if line.strip()]
        assert events[0]["type"] == "start"
        assert events[-1]["type"] == "final"
        assert events[-1]["ok"] is True
        assert "commands" in events[-1]["output"]

        status, body = _request(
            socket_path,
            "/v1/chat/stream",
            token,
            method="POST",
            body=json.dumps({"message": "/help", "perms": "yolo"}),
        )
        assert status == 400
        assert "yolo" in body
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_an_idle_connection_is_dropped_after_the_read_timeout(tmp_path: Path, monkeypatch) -> None:
    """Review A9: a silent client must not hold a handler thread forever."""
    assert control_server.ControlHandler.timeout is not None
    assert 0 < control_server.ControlHandler.timeout <= 60
    monkeypatch.setattr(control_server.ControlHandler, "timeout", 0.3)
    server, socket_path, _token_path, thread = _start(tmp_path)
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(5.0)
        client.connect(str(socket_path))
        client.sendall(b"GET /v1/snapshot HTTP/1.1\r\n")  # a partial header, then silence
        assert client.recv(1024) == b""  # the server closed it instead of waiting forever
        client.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_a_non_ascii_authorization_header_is_a_401_not_a_dropped_connection(tmp_path: Path) -> None:
    server, socket_path, _token_path, thread = _start(tmp_path)
    try:
        raw = b"GET /v1/snapshot HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer \xc3\xa9\r\nConnection: close\r\n\r\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            sock.connect(str(socket_path))
            sock.sendall(raw)
            reply = b""
            while chunk := sock.recv(4096):
                reply += chunk
        assert reply.startswith(b"HTTP/1.1 401"), reply[:80]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

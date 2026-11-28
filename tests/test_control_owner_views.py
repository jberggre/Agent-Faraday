"""The workbench's Connectors, Autonomy and Screen views are backed by these routes.

Each test drives the real control handler over its Unix socket, so the thing
under test is the same path the owner's browser uses through the loopback host.
"""
from __future__ import annotations

import base64
import http.client
import json
import socket
import threading
from pathlib import Path

from faraday_ops import desktop
from faraday_ops.control import server as control_server

CFG = {"desktop": {"enabled": True, "max_actions_per_minute": 120}, "daemon": {"autonomy": {"cadence_s": 900}}}


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float = 10.0) -> None:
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
        dict(CFG),
        socket_path=socket_path,
        token_path=token_path,
        snapshot_fn=lambda _cfg: {"ok": True},
        interval=5.0,
    )
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return server, socket_path, token_path, thread


def _request(socket_path: Path, route: str, token: str, method: str = "GET", body: dict | None = None):
    conn = UnixHTTPConnection(socket_path)
    headers = {"Authorization": f"Bearer {token}"}
    payload = None
    if body is not None:
        payload = json.dumps(body)
        headers["Content-Type"] = "application/json"
    conn.request(method, route, body=payload, headers=headers)
    response = conn.getresponse()
    text = response.read().decode("utf-8")
    status = response.status
    conn.close()
    return status, json.loads(text) if text else {}


def _owner_data_dir(monkeypatch, tmp_path: Path) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    return data


def test_the_three_views_have_read_routes_and_refuse_writes(tmp_path: Path, monkeypatch) -> None:
    assert {"/v1/connectors", "/v1/autonomy", "/v1/desktop", "/v1/desktop/capture"} <= control_server.READ_ROUTES
    _owner_data_dir(monkeypatch, tmp_path)
    server, socket_path, token_path, thread = _start(tmp_path)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        for route in ("/v1/desktop", "/v1/desktop/capture", "/v1/connectors"):
            status, _payload = _request(socket_path, route, token, method="POST", body={})
            assert status == 405, route
        # `/v1/autonomy` is both readable and steerable; an empty action is refused.
        status, payload = _request(socket_path, "/v1/autonomy", token, method="POST", body={})
        assert status == 400
        assert payload["error"]["code"] == "invalid_request"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_capture_without_a_grant_is_refused_and_returns_no_image(tmp_path: Path, monkeypatch) -> None:
    data = _owner_data_dir(monkeypatch, tmp_path)
    server, socket_path, token_path, thread = _start(tmp_path)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, payload = _request(socket_path, "/v1/desktop/capture", token)
        assert status == 403
        assert payload["ok"] is False
        assert payload["error"]["code"] == "no_grant"
        assert "image" not in payload
        assert "grant" in payload["error"]["message"].lower() or "no desktop grant" in payload["error"]["message"]
        assert not (data / "desktop" / "live.png").exists()
        # The status route agrees: the panel has no grant to show.
        status, status_payload = _request(socket_path, "/v1/desktop", token)
        assert status == 200
        assert status_payload["enabled"] is True
        assert status_payload["grant"] is None
        assert isinstance(status_payload["recent_grants"], list)
        assert isinstance(status_payload["capabilities"], dict)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_capture_with_a_grant_returns_a_frame_from_the_rolling_path(tmp_path: Path, monkeypatch) -> None:
    data = _owner_data_dir(monkeypatch, tmp_path)
    cfg = dict(CFG)
    granted = desktop.grant(cfg, 2, "watch the screen panel")
    assert granted["ok"] is True
    calls: list[Path] = []
    png = b"\x89PNG\r\n\x1a\npanel"

    def fake_screenshot(_cfg, *, path=None, region=None, now=None, grants_override=None):
        calls.append(Path(path))
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(png)
        return {"ok": True, "action": "screenshot", "at": "2026-11-25T00:00:00+00:00", "sha256": "deadbeef", "size": [4, 3]}

    monkeypatch.setattr(desktop, "screenshot", fake_screenshot)
    server, socket_path, token_path, thread = _start(tmp_path)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, payload = _request(socket_path, "/v1/desktop/capture", token)
        assert status == 200, payload
        assert payload["ok"] is True
        assert base64.b64decode(payload["image"]) == png
        assert payload["media_type"] == "image/png"
        assert payload["bytes"] == len(png)
        assert payload["size"] == [4, 3]
        assert payload["grant"]["id"] == granted["grant"]["id"]
        assert payload["grant"]["remaining_s"] > 0
        assert calls == [data / "desktop" / "live.png"]
        # The frame is inside the owner's data directory, never the repository.
        assert Path(payload["path"]).is_relative_to(data)
        assert (data / "desktop" / "live.png").read_bytes() == png
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    desktop.revoke(cfg)


def test_a_wide_frame_is_scaled_for_the_panel_but_kept_full_on_disk(tmp_path: Path, monkeypatch) -> None:
    from PIL import Image

    data = _owner_data_dir(monkeypatch, tmp_path)
    cfg = dict(CFG)
    assert desktop.grant(cfg, 2, "check the scaled frame")["ok"] is True
    wide = tmp_path / "wide.png"
    Image.new("RGB", (2400, 600), (12, 24, 36)).save(wide, "PNG")
    full = wide.read_bytes()

    def fake_screenshot(_cfg, *, path=None, region=None, now=None, grants_override=None):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(full)
        return {"ok": True, "at": "2026-11-25T00:00:00+00:00", "sha256": "deadbeef", "size": [2400, 600]}

    monkeypatch.setattr(desktop, "screenshot", fake_screenshot)
    server, socket_path, token_path, thread = _start(tmp_path)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, payload = _request(socket_path, "/v1/desktop/capture", token)
        assert status == 200, payload
        assert payload["size"] == [1920, 480]
        assert payload["captured_size"] == [2400, 600]
        assert payload["bytes"] < len(full)
        assert (data / "desktop" / "live.png").read_bytes() == full
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    desktop.revoke(cfg)


def test_capture_stops_after_the_grant_is_revoked(tmp_path: Path, monkeypatch) -> None:
    data = _owner_data_dir(monkeypatch, tmp_path)
    cfg = dict(CFG)
    png = b"\x89PNG\r\n\x1a\npanel"

    def fake_screenshot(_cfg, *, path=None, region=None, now=None, grants_override=None):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(png)
        return {"ok": True, "at": "2026-11-25T00:00:00+00:00", "sha256": "deadbeef", "size": [4, 3]}

    granted = desktop.grant(cfg, 2, "watch then revoke")
    assert granted["ok"] is True
    real_screenshot = desktop.screenshot
    monkeypatch.setattr(desktop, "screenshot", fake_screenshot)
    server, socket_path, token_path, thread = _start(tmp_path)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, _payload = _request(socket_path, "/v1/desktop/capture", token)
        assert status == 200
        # Revocation is the owner's command; the very next request must refuse
        # even though the image file is still on disk.
        desktop.revoke(cfg)
        # Put back only the real screenshot: monkeypatch.undo() would also undo the suite's
        # environment isolation, and the refusal below would be journalled in the real data dir.
        monkeypatch.setattr(desktop, "screenshot", real_screenshot)
        status, payload = _request(socket_path, "/v1/desktop/capture", token)
        assert status == 403
        assert payload["error"]["code"] == "no_grant"
        assert "image" not in payload
        assert (data / "desktop" / "live.png").exists()
        status, status_payload = _request(socket_path, "/v1/desktop", token)
        assert status_payload["grant"] is None
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_the_connectors_route_installs_a_pack_and_names_the_missing_env(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops import connectors

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    _owner_data_dir(monkeypatch, tmp_path)
    plugins = tmp_path / "plugins"
    monkeypatch.setattr(connectors, "plugins_dir", lambda: plugins)
    server, socket_path, token_path, thread = _start(tmp_path)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, payload = _request(socket_path, "/v1/connectors", token)
        assert status == 200
        row = next(item for item in payload["rows"] if item["id"] == "github")
        assert row["can_install"] is True
        assert row["installed"] is False

        status, payload = _request(socket_path, "/v1/connectors/install", token, method="POST", body={"id": "github"})
        assert status == 200, payload
        assert payload["ok"] is True
        assert payload["status"] == "installed_disabled"
        assert payload["missing_env"] == ["GITHUB_TOKEN"]
        assert payload["state"] == "needs_setup"
        on_disk = plugins / "github" / "plugin.json"
        assert on_disk.is_file()
        assert json.loads(on_disk.read_text(encoding="utf-8"))["id"] == "github"

        status, payload = _request(socket_path, "/v1/connectors", token)
        row = next(item for item in payload["rows"] if item["id"] == "github")
        assert row["installed"] is True
        assert row["state"] == "needs_setup"
        assert row["missing_env"] == ["GITHUB_TOKEN"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_a_rejected_request_is_answered_only_after_its_body_has_been_read(tmp_path: Path, monkeypatch) -> None:
    """An early answer that leaves the body unread breaks the client (EPIPE) and, on a kept-alive
    connection, makes the leftover bytes the start of the next request."""
    import socket

    _owner_data_dir(monkeypatch, tmp_path)
    server, socket_path, token_path, thread = _start(tmp_path)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        body = b'{"padding": "' + b"x" * 400 + b'"}'
        head = (
            f"POST /v1/desktop HTTP/1.1\r\nHost: control\r\nAuthorization: Bearer {token}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
        ).encode()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(1.0)
            client.connect(str(socket_path))
            client.sendall(head + body[:100])  # the route is read-only, but the client is mid-body
            client.settimeout(0.4)
            try:
                early = client.recv(4096)
            except TimeoutError:
                early = b""
            assert early == b"", "the server answered before it had read the whole request"
            client.settimeout(5.0)
            client.sendall(body[100:])
            answer = client.recv(4096)
            assert answer.startswith(b"HTTP/1.1 405"), answer[:60]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_an_unauthorised_request_is_also_answered_only_after_its_body_has_been_read(tmp_path: Path, monkeypatch) -> None:
    """The 401 path had the same early answer: a client sending a body with a wrong token got a broken pipe."""
    import socket

    _owner_data_dir(monkeypatch, tmp_path)
    server, socket_path, _token_path, thread = _start(tmp_path)
    try:
        body = b'{"padding": "' + b"x" * 400 + b'"}'
        head = (
            "POST /v1/autonomy HTTP/1.1\r\nHost: control\r\nAuthorization: Bearer not-the-token\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
        ).encode()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(socket_path))
            client.sendall(head + body[:100])
            client.settimeout(0.4)
            try:
                early = client.recv(4096)
            except TimeoutError:
                early = b""
            assert early == b"", "the server answered 401 before it had read the whole request"
            client.settimeout(5.0)
            client.sendall(body[100:])
            assert client.recv(4096).startswith(b"HTTP/1.1 401")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

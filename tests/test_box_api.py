"""Hermetic HTTP tests for /v1/box/status and /v1/box/profile."""
from __future__ import annotations

import http.client
import json
import socket
import threading
from pathlib import Path
from typing import Any

import pytest

from faraday_ops.box.receipts import write_receipt
from faraday_ops.control.server import make_server
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.store import WorkbenchStore


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str, timeout: float = 5.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def _request(
    socket_path: str,
    token: str,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    conn = _UnixHTTPConnection(socket_path)
    headers = {"Authorization": f"Bearer {token}"}
    raw: bytes | None = None
    if body is not None:
        raw = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(raw))
    conn.request(method, path, body=raw, headers=headers)
    resp = conn.getresponse()
    data = json.loads(resp.read().decode("utf-8"))
    conn.close()
    return resp.status, data


@pytest.fixture()
def box_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fhome = tmp_path / "faraday_home"
    uhome = tmp_path / "user_home"
    fhome.mkdir()
    uhome.mkdir()
    monkeypatch.setenv("FARADAY_HOME", str(fhome))
    monkeypatch.setenv("HOME", str(uhome))

    cfg: dict[str, Any] = {
        "paths": {"data_dir": str(tmp_path / "data")},
        "box": {"enabled": False},
    }
    store = WorkbenchStore(tmp_path / "workbench.db")
    wb = WorkbenchService(cfg, store=store, home=uhome)
    sock = tmp_path / "ctrl.sock"
    tok = tmp_path / "ctrl.token"
    srv = make_server(cfg, socket_path=sock, token_path=tok, workbench=wb)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield str(sock), srv.token, srv, fhome
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_box_status_and_receipt_limit(box_server) -> None:
    sock, token, _srv, fhome = box_server
    for i in range(4):
        write_receipt(
            {
                "id": f"fb-20261213-00000{i}",
                "ts": "2026-12-13T10:00:00Z",
                "tool": "claude",
                "event": "PreToolUse",
                "question_redacted": f"check {i}",
                "return": "findings",
            },
            home=fhome,
        )

    status, payload = _request(sock, token, "GET", "/v1/box/status?limit=2")
    assert status == 200
    assert payload["ok"] is True
    assert payload["profile"]["name"] == "custom"
    assert isinstance(payload["doctor"], dict)
    assert "rungs" in payload["doctor"]
    assert len(payload["receipts"]) == 2
    assert payload["promotion"]["ready"] is False


def test_box_profile_set_valid_and_refused_routes(box_server) -> None:
    sock, token, srv, fhome = box_server

    # Read-only check
    status, payload = _request(sock, token, "POST", "/v1/box/status", {})
    assert status == 405
    assert payload["ok"] is False

    # Valid preset
    status, payload = _request(sock, token, "POST", "/v1/box/profile", {"profile": "strict"})
    assert status == 200
    assert payload["ok"] is True
    assert payload["name"] == "strict"
    assert payload["settings"]["enabled"] is True
    assert payload["settings"]["eager_review"] is True
    assert srv.cfg["box"]["enabled"] is True
    assert (fhome / "config.yaml").is_file()

    # Reflected on subsequent GET
    status, get_payload = _request(sock, token, "GET", "/v1/box/status")
    assert status == 200
    assert get_payload["profile"]["name"] == "strict"

    # Valid custom settings dict
    status, payload = _request(
        sock,
        token,
        "POST",
        "/v1/box/profile",
        {"settings": {"enabled": True, "ask_on_medium": False, "eager_review": False}},
    )
    assert status == 200
    assert payload["ok"] is True
    assert payload["settings"]["ask_on_medium"] is False


def test_box_profile_invalid_returns_400(box_server) -> None:
    sock, token, _srv, _fhome = box_server

    for bad_body in (
        {},
        {"profile": ""},
        {"profile": "   "},
        {"settings": {}},
        {"profile": "nonexistent_preset"},
        {"settings": {"unknown_key": True}},
        {"settings": {"enabled": "not-a-bool"}},
    ):
        status, payload = _request(sock, token, "POST", "/v1/box/profile", bad_body)
        assert status == 400, f"expected 400 for {bad_body!r}, got {status}: {payload}"
        assert payload["ok"] is False

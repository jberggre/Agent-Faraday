"""A refused capture and an unreachable control service are different answers.

The Screen panel stops on the first and retries on the second. That distinction
lives in the transport: the control service answers 403 `no_grant`, while the
loopback host answers 502 when the control socket is gone. This drives both
through the real host and a real control server, including the restart.
"""
from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path

from faraday_ops import desktop
from faraday_ops.control import server as control_server
from faraday_ops.workbench import host as host_mod

CFG = {"desktop": {"enabled": True, "max_actions_per_minute": 120}}
PNG = b"\x89PNG\r\n\x1a\npanel"


def _start_control(tmp_path: Path):
    server = control_server.make_server(
        dict(CFG),
        socket_path=tmp_path / "control.sock",
        token_path=tmp_path / "control.token",
        snapshot_fn=lambda _cfg: {"ok": True},
        interval=5.0,
    )
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return server, thread


def _stop_control(server, thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def _request(port: int, cookie: str, path: str = "/admin/api/faraday/desktop/capture"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}", "Cookie": f"{host_mod.COOKIE_NAME}={cookie}"})
    response = conn.getresponse()
    body = response.read()
    status = response.status
    conn.close()
    return status, json.loads(body) if body else {}


def test_a_restarting_control_service_is_transport_not_refusal(tmp_path: Path, monkeypatch) -> None:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))

    def fake_screenshot(_cfg, *, path=None, region=None, now=None, grants_override=None):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(PNG)
        return {"ok": True, "at": "2026-11-25T00:00:00+00:00", "sha256": "cafe0001", "size": [4, 3]}

    monkeypatch.setattr(desktop, "screenshot", fake_screenshot)
    cfg = dict(CFG)
    granted = desktop.grant(cfg, 3, "watch across a restart")
    assert granted["ok"] is True
    grant_id = granted["grant"]["id"]

    control, control_thread = _start_control(tmp_path)
    host = host_mod.WorkbenchHost(
        app_root=Path(__file__).resolve().parents[1] / "web" / "workbench",
        socket_path=tmp_path / "control.sock",
        token_path=tmp_path / "control.token",
    )
    host.start()
    try:
        status, frame = _request(host.port, host.session)
        assert status == 200, frame
        assert frame["grant"]["id"] == grant_id
        first_sha = frame["sha256"]

        # The service goes away mid-poll. The host cannot reach the socket.
        _stop_control(control, control_thread)
        status, payload = _request(host.port, host.session)
        assert status == 502
        assert payload["ok"] is False
        assert "not answering" in payload["reason"]
        assert "no_grant" not in json.dumps(payload)
        # Nothing about the grant changed: this is retryable, not a refusal.
        assert desktop.active_grant(cfg)["id"] == grant_id
        assert desktop.status(cfg)["grant"]["remaining_s"] > 0

        # The service comes back on the same socket; the next poll succeeds and
        # the same grant is still the one authorising it.
        control, control_thread = _start_control(tmp_path)
        status, frame = _request(host.port, host.session)
        assert status == 200, frame
        assert frame["grant"]["id"] == grant_id
        assert frame["sha256"] == first_sha
    finally:
        host.close()
        control.shutdown()
        control.server_close()
        control_thread.join(timeout=2)
        desktop.revoke(cfg)


def test_the_same_request_is_a_refusal_without_a_grant(tmp_path: Path, monkeypatch) -> None:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    control, control_thread = _start_control(tmp_path)
    host = host_mod.WorkbenchHost(
        app_root=Path(__file__).resolve().parents[1] / "web" / "workbench",
        socket_path=tmp_path / "control.sock",
        token_path=tmp_path / "control.token",
    )
    host.start()
    try:
        status, payload = _request(host.port, host.session)
        assert status == 403
        assert payload["error"]["code"] == "no_grant"
        assert "image" not in payload
    finally:
        host.close()
        _stop_control(control, control_thread)

from __future__ import annotations

import http.client
import json
import socket
import threading
from pathlib import Path

from faraday_ops import budget
from faraday_ops.control import server as control_server
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore

CFG = {
    "daemon": {"gpu_minutes_per_day": 10, "gpu_extend_step_minutes": 15},
    "workbench": {"checkpoints": {"enabled": False}},
}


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
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.05},
        daemon=True,
    )
    thread.start()
    return server, socket_path, token_path, thread


def _request(
    socket_path: Path,
    route: str,
    token: str,
    method: str = "GET",
    body: dict | None = None,
):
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


def test_gpu_status_and_extensions_use_configured_and_explicit_amounts(
    tmp_path: Path, monkeypatch
) -> None:
    data = _owner_data_dir(monkeypatch, tmp_path)
    server, socket_path, token_path, thread = _start(tmp_path)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, payload = _request(socket_path, "/v1/gpu", token)
        assert status == 200
        assert payload == {
            "day": budget.local_day(CFG),
            "spent": 0.0,
            "cap": 10.0,
            "extra": 0.0,
            "remaining": 10.0,
            "extend_step_minutes": 15.0,
        }

        status, payload = _request(
            socket_path, "/v1/gpu/extend", token, method="POST", body={}
        )
        assert status == 200
        assert payload["cap"] == 25.0
        assert payload["extra"] == 15.0
        assert payload["extend_step_minutes"] == 15.0

        status, payload = _request(
            socket_path,
            "/v1/gpu/extend",
            token,
            method="POST",
            body={"minutes": 3},
        )
        assert status == 200
        assert payload["cap"] == 28.0
        assert payload["extra"] == 18.0
        assert (data / budget.STATE_NAME).is_file()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_gpu_extend_rejects_invalid_amount_and_enforces_route_methods(
    tmp_path: Path, monkeypatch
) -> None:
    _owner_data_dir(monkeypatch, tmp_path)
    server, socket_path, token_path, thread = _start(tmp_path)
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, payload = _request(
            socket_path,
            "/v1/gpu/extend",
            token,
            method="POST",
            body={"minutes": "nonsense"},
        )
        assert status == 400
        assert payload["error"]["code"] == "invalid_request"

        status, _payload = _request(
            socket_path, "/v1/gpu/extend", token, method="GET"
        )
        assert status == 405
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_gpu_routes_are_owner_only(tmp_path: Path, monkeypatch) -> None:
    _owner_data_dir(monkeypatch, tmp_path)
    server, socket_path, _token_path, thread = _start(tmp_path)
    try:
        for route, method, body in (
            ("/v1/gpu", "GET", None),
            ("/v1/gpu/extend", "POST", {}),
        ):
            status, _payload = _request(
                socket_path, route, "not-the-owner", method=method, body=body
            )
            assert status == 401, route
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_spent_allowance_refusal_offers_extension_but_hot_refusal_does_not(
    tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("FARADAY_HOME", str(home))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    cfg = {
        **CFG,
        "daemon": {**CFG["daemon"], "gpu_minutes_per_day": 10},
    }
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = WorkbenchStore(tmp_path / "workbench.db")
    bus = EventBus(store)
    runtime = AgentRuntime(
        cfg,
        store=store,
        bus=bus,
        model_factory=lambda _cfg, _agent: None,
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "daemon_budget.json",
    )
    day = budget.local_day(cfg)
    budget.save_state(
        cfg,
        {**budget.empty_state(day), "minutes": 10},
        path=tmp_path / "daemon_budget.json",
    )
    refused = runtime.start(RunRequest("spent budget", str(workspace)))
    reason = refused["run"]["reason"]
    assert "faraday gpu extend" in reason
    expected_extension = {
        "minutes": 15.0,
        "command": "faraday gpu extend",
        "route": "/v1/gpu/extend",
    }
    assert refused["extend"] == expected_extension
    assert refused["run"]["budget"]["extend"] == expected_extension

    hot_workspace = tmp_path / "hot-workspace"
    hot_workspace.mkdir()
    hot_runtime = AgentRuntime(
        cfg,
        store=store,
        bus=bus,
        model_factory=lambda _cfg, _agent: None,
        gpu_sampler=lambda: budget.GpuSample(
            util_pct=0, temp_c=90, measured=True
        ),
        budget_path=tmp_path / "daemon_budget.json",
    )
    hot = hot_runtime.start(RunRequest("hot gpu", str(hot_workspace)))
    hot_reason = hot["run"]["reason"]
    assert "faraday gpu extend" not in hot_reason
    assert "extend" not in hot["run"]["budget"]

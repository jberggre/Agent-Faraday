from __future__ import annotations

import http.client
import json
import socket
import subprocess
import threading
from pathlib import Path

import pytest

from faraday_ops import units
from faraday_ops.control import server as control_server
from faraday_ops.workbench.automations import CONFIRM_APPLY, AutomationService
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.store import WorkbenchStore


@pytest.fixture(autouse=True)
def _systemd_backend(monkeypatch):
    monkeypatch.setenv("FARADAY_UNIT_BACKEND", "systemd")


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float = 10.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self.unix_path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def request(
    path: Path, route: str, token: str, method: str = "GET", body: dict | None = None
):
    connection = UnixHTTPConnection(path)
    encoded = json.dumps(body) if body is not None else None
    headers = {"Authorization": f"Bearer {token}"}
    if encoded is not None:
        headers["Content-Type"] = "application/json"
    connection.request(method, route, body=encoded, headers=headers)
    response = connection.getresponse()
    raw = response.read().decode("utf-8")
    status = response.status
    connection.close()
    return status, json.loads(raw)


def fake_system(argv: list[str]):
    if "show" in argv:
        return subprocess.CompletedProcess(
            argv,
            0,
            "UnitFileState=enabled\nActiveState=inactive\nNextElapseUSecRealtime=Tue 2026-11-25 04:15:00 MST\nResult=success\n",
            "",
        )
    return subprocess.CompletedProcess(argv, 0, "", "")


def fake_analyze(argv: list[str]):
    return subprocess.CompletedProcess(
        argv, 0, "Next elapse: Wed 2026-11-25 04:15:00 MST\n", ""
    )


def fake_journal(argv: list[str]):
    return subprocess.CompletedProcess(
        argv,
        0,
        json.dumps({"__REALTIME_TIMESTAMP": "1764070000000000", "MESSAGE": "ran"})
        + "\n",
        "",
    )


def start(tmp_path: Path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    declaration = tmp_path / "daemons.json"
    units.save(
        units.parse_document(
            {
                "daemons": [
                    {
                        "name": "ticker",
                        "command": ["/bin/true"],
                        "description": "Ticker",
                        "cadence": {"tier": "cron", "on_calendar": "*-*-* *:00:00"},
                    }
                ]
            }
        ),
        declaration,
    )
    store = WorkbenchStore(tmp_path / "workbench.db")
    store.migrate()
    automation = AutomationService(
        daemons_path=declaration,
        unit_dir=tmp_path / "units",
        user_dir=tmp_path / "user-units",
        runner=fake_system,
        analyze_runner=fake_analyze,
        journal_runner=fake_journal,
        audit_path=tmp_path / "audit.jsonl",
    )
    service = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, sessions),
        automations=automation,
    )
    socket_path = tmp_path / "control.sock"
    token_path = tmp_path / "control.token"
    server = control_server.make_server(
        {},
        socket_path=socket_path,
        token_path=token_path,
        snapshot_fn=lambda _cfg: {"ok": True},
        workbench=service,
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    return server, socket_path, token_path.read_text().strip(), thread, declaration


def test_automation_routes_validate_preview_apply_run_and_history(tmp_path: Path):
    server, socket_path, token, thread, declaration = start(tmp_path)
    try:
        status, payload = request(socket_path, "/v1/workbench/automations", token)
        assert status == 200
        assert payload["rows"][0]["name"] == "ticker"

        body = {
            "name": "ticker",
            "cadence": {"tier": "cron", "on_calendar": "Mon *-*-* 04:15:00"},
        }
        status, payload = request(
            socket_path, "/v1/workbench/automations/validate", token, "POST", body
        )
        assert status == 200
        assert payload["changes"]["cadence"]

        status, preview = request(
            socket_path, "/v1/workbench/automations/preview", token, "POST", body
        )
        assert status == 200
        assert preview["confirm"] == CONFIRM_APPLY
        assert "Mon *-*-* 04:15:00" in preview["diff"]

        status, applied = request(
            socket_path,
            "/v1/workbench/automations/apply",
            token,
            "POST",
            {"preview_id": preview["preview_id"], "confirm": CONFIRM_APPLY},
        )
        assert status == 200
        assert applied["report"]["written"]
        assert "Mon *-*-* 04:15:00" in declaration.read_text()

        status, ran = request(
            socket_path, "/v1/workbench/automations/ticker/run", token, "POST", {}
        )
        assert status == 200
        assert ran["success"] is True

        status, history = request(
            socket_path, "/v1/workbench/automations/ticker/history?limit=5", token
        )
        assert status == 200
        assert history["entries"][0]["message"] == "ran"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

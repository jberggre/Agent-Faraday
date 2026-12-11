"""GET and POST /v1/workbench/roster: the App's "Helpers by job" tab reads and saves the roster."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from faraday_ops import paths, router
from faraday_ops.control import server as control_server
from faraday_ops.workbench import WorkbenchStore
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.service import WorkbenchService

from test_team_advice_m2 import http_request, start_server


def _cfg() -> dict:
    providers = [
        {
            "name": name,
            "mode": "batch",
            "command": [f"stub-{name}", "{prompt}"],
            "read_only": read_only,
            "family": name,
            "capabilities": ["code", "text"],
        }
        for name, read_only in (("reader", True), ("writer", False))
    ]
    return {"offload": {"enabled": True, "chain": ["reader", "writer"], "providers": providers}}


@pytest.fixture
def routing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "routing.json"
    monkeypatch.setattr(router.paths, "routing_file", lambda: target)
    return target


def _service(tmp_path: Path) -> WorkbenchService:
    store = WorkbenchStore(paths.workbench_db())
    store.migrate()
    return WorkbenchService(_cfg(), store=store, conversations=ConversationIndex(store, tmp_path / "s"))


def test_the_routes_are_registered() -> None:
    assert "/v1/workbench/roster" in control_server.READ_ROUTES
    assert "/v1/workbench/roster" in control_server.WRITE_ROUTES
    assert control_server.ControlHandler._GET_ROUTES["/v1/workbench/roster"] == "_get_workbench_roster"


def test_get_and_post_over_http(tmp_path: Path, routing_file: Path) -> None:
    server, socket_path, token, thread = start_server(tmp_path, _service(tmp_path))
    try:
        status, payload = http_request(socket_path, "/v1/workbench/roster", token)
        assert status == 200 and payload["ok"] is True
        assert [row["role"] for row in payload["roles"]][:2] == ["implement", "mechanical"]

        status, payload = http_request(
            socket_path, "/v1/workbench/roster", token, "POST", {"role": "review", "helpers": ["reader"]}
        )
        assert status == 200, payload
        assert payload["saved"]["helpers"] == ["reader"]
        review = next(row for row in payload["roles"] if row["role"] == "review")
        assert review["custom"] is True and review["order"] == ["reader"]
        assert json.loads(routing_file.read_text())["roles"] == {"review": ["reader"]}

        status, payload = http_request(
            socket_path, "/v1/workbench/roster", token, "POST", {"role": "review", "reset": True}
        )
        assert status == 200 and payload["saved"]["reset"] is True
        assert json.loads(routing_file.read_text())["roles"] == {}

        status, payload = http_request(
            socket_path, "/v1/workbench/roster", token, "POST", {"role": "review", "helpers": ["ghost"]}
        )
        assert status == 400
        assert "no helper named ghost" in json.dumps(payload)

        status, payload = http_request(
            socket_path, "/v1/workbench/roster", token, "POST", {"role": "review", "helpers": "reader"}
        )
        assert status == 400
    finally:
        server.shutdown()
        thread.join(timeout=3)

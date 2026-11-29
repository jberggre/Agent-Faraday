"""The quotas payload: GPU minutes, helper pools and hosted spend, read-only and owner-only."""

from __future__ import annotations

import threading
from pathlib import Path

from faraday_ops import quota_pools
from faraday_ops.control import server as control_server
from test_workbench_setup import request, service  # noqa: F401  (service is a fixture)


def test_quotas_report_gpu_minutes_pools_and_spend(service, monkeypatch) -> None:  # noqa: F811
    workbench, _store, _root = service
    monkeypatch.setattr(quota_pools, "pool_status", lambda _cfg: [{"id": "copilot", "burn_active": False}])
    payload = workbench.quotas()
    assert payload["ok"] is True
    assert payload["gpu"] == {"day": "2026-01-01", "spent_minutes": 0.0, "cap_minutes": 90.0, "remaining_minutes": 90.0}
    assert payload["pools"] == [{"id": "copilot", "burn_active": False}]
    assert payload["spend"]["usd"] == 0 and "month" in payload["spend"]


def test_a_broken_pool_file_does_not_hide_the_rest(service, monkeypatch) -> None:  # noqa: F811
    workbench, _store, _root = service

    def boom(_cfg):
        raise ValueError("bad pools")

    monkeypatch.setattr(quota_pools, "pool_status", boom)
    payload = workbench.quotas()
    assert payload["ok"] and payload["pools"] == [] and "bad pools" in payload["pools_error"]
    assert payload["gpu"]["remaining_minutes"] == 90.0


def test_the_quotas_route_needs_the_owner_token(service, tmp_path: Path) -> None:  # noqa: F811
    workbench, _store, _root = service
    socket_path, token_path = tmp_path / "control.sock", tmp_path / "control.token"
    server = control_server.make_server(
        {}, socket_path=socket_path, token_path=token_path, snapshot_fn=lambda _cfg: {"ok": True}, workbench=workbench
    )
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        assert request(socket_path, "/v1/workbench/quotas", "")[0] == 401
        status, payload = request(socket_path, "/v1/workbench/quotas", token)
        assert status == 200 and {"gpu", "pools", "spend"} <= set(payload)
    finally:
        server.shutdown()

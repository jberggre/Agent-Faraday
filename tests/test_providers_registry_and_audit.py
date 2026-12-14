"""Hermetic tests for structured provider registry, SecretBroker env scoping, and ChainedAuditLog endpoints."""
from __future__ import annotations

import http.client
import json
import socket
import threading
from pathlib import Path
from typing import Any

import pytest

from faraday_ops import providers_registry
from faraday_ops.control import security_api
from faraday_ops.control.server import make_server
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.store import WorkbenchStore


class _UnixConn(http.client.HTTPConnection):
    def __init__(self, sock_path: str) -> None:
        super().__init__("localhost", timeout=5)
        self.sock_path = sock_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(5)
        sock.connect(self.sock_path)
        self.sock = sock


def _uds_req(sock: str, token: str, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    conn = _UnixConn(sock)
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


def test_scoped_provider_env_filters_unrelated_secrets(tmp_path: Path) -> None:
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text(
        "XAI_API_KEY='xai-allowed-value'\nOPENAI_API_KEY='sk-must-not-leak'\nFARADAY_TELEGRAM_TOKEN='bot-secret'\n",
        encoding="utf-8",
    )
    fhome = tmp_path / "fhome"
    fhome.mkdir()
    scoped = providers_registry.scoped_provider_env(
        ("XAI_API_KEY",),
        secrets_path=secrets_file,
        base_env={"PATH": "/usr/bin", "HOME": str(tmp_path), "UNRELATED_TOKEN": "nope"},
        home=fhome,
    )
    assert scoped.get("XAI_API_KEY") == "xai-allowed-value"
    assert scoped.get("PATH") == "/usr/bin"
    assert "OPENAI_API_KEY" not in scoped
    assert "FARADAY_TELEGRAM_TOKEN" not in scoped
    assert "UNRELATED_TOKEN" not in scoped


def test_providers_status_reports_all_five_structured_adapters(tmp_path: Path) -> None:
    fhome = tmp_path / "fhome"
    fhome.mkdir()
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("", encoding="utf-8")
    cfg = {
        "providers": {
            "grok": {"enabled": True, "model": "grok-3"},
        },
        "accounts": {
            "microsoft_copilot": {"enabled": False, "tenant_profile": "enterprise"},
        },
    }
    res = providers_registry.providers_status(
        cfg,
        secrets_path=secrets_file,
        base_env={"PATH": "/bin", "XAI_API_KEY": "xai-key-test"},
        home=fhome,
    )
    assert res["ok"] is True
    by_id = {row["id"]: row for row in res["providers"]}
    assert set(by_id) == {
        "claude_subscription_controlled",
        "claude_api_isolated",
        "codex",
        "grok",
        "m365_copilot",
    }
    assert by_id["grok"]["enabled"] is True
    assert by_id["grok"]["auth"]["authenticated"] is True
    assert by_id["m365_copilot"]["opt_in"] is True
    assert by_id["m365_copilot"]["enabled"] is False
    assert "disabled" in by_id["m365_copilot"]["auth"]["detail"].lower()


def test_control_security_audit_and_providers_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
        status, audit_empty = _uds_req(str(sock), srv.token, "GET", "/v1/security/audit/verify")
        assert status == 200
        assert audit_empty["ok"] is True
        assert audit_empty["valid"] is True
        assert audit_empty["count"] == 0

        # Mutate Box profile -> appends chained audit entry.
        box_status, box_res = _uds_req(str(sock), srv.token, "POST", "/v1/box/profile", {"profile": "strict"})
        assert box_status == 200
        assert box_res["ok"] is True

        status, audit_after = _uds_req(str(sock), srv.token, "GET", "/v1/security/audit/verify?limit=10")
        assert status == 200
        assert audit_after["valid"] is True
        assert audit_after["count"] == 1
        assert audit_after["entries"][0]["event_type"] == "box.profile.updated"

        # Verify tampering with the JSONL chain is caught immediately.
        chain_file = security_api.default_audit_log(home=fhome).path
        lines = chain_file.read_text(encoding="utf-8").splitlines()
        tampered = json.loads(lines[0])
        tampered["payload"]["profile"] = "audit"
        chain_file.write_text(json.dumps(tampered) + "\n", encoding="utf-8")

        status, audit_bad = _uds_req(str(sock), srv.token, "GET", "/v1/security/audit/verify")
        assert status == 200
        assert audit_bad["valid"] is False

        # Live provider status route.
        pstatus, pbody = _uds_req(str(sock), srv.token, "GET", "/v1/workbench/providers")
        assert pstatus == 200
        assert pbody["ok"] is True
        assert len(pbody["providers"]) == 5
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)

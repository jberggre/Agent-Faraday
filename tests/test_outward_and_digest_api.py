"""Hermetic tests for outward approvals, standing grants, runtime digests, and route explanations."""
from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from faraday_ops.budget import GpuSample
from faraday_ops.control.server import make_server
from faraday_ops.safety.approvals import build_approval_card
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import AgentRuntime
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


class _FakeModel:
    def __init__(self, replies: list[ModelReply], model_name: str = "qwen3:8b") -> None:
        self._replies = list(replies)
        self.model = model_name
        self.on_fallback = None

    def chat(self, messages, tools, **kwargs):
        if self._replies:
            return self._replies.pop(0)
        return ModelReply("done", [], {"prompt": 1, "completion": 1})


def _fake_gpu_sample() -> GpuSample:
    return GpuSample(measured=False, driver_present=False)


def _wait_for_pending_approval(runtime: AgentRuntime, run_id: str, timeout: float = 5.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        inspected = runtime.inspect(run_id)
        pending = [a for a in inspected["approvals"] if a["status"] == "pending"]
        if pending and any(e["kind"] == "run.approval" for e in inspected["events"]):
            return pending[0]
        time.sleep(0.02)
    raise AssertionError("timed out waiting for pending approval")


def _wait_for_run_done(runtime: AgentRuntime, run_id: str, timeout: float = 5.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        inspected = runtime.inspect(run_id)
        if inspected["run"]["status"] in ("succeeded", "failed", "cancelled"):
            return inspected
        time.sleep(0.02)
    raise AssertionError("timed out waiting for run completion")


@pytest.fixture()
def hermetic_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fhome = tmp_path / "faraday_home"
    uhome = tmp_path / "user_home"
    ws = tmp_path / "workspace"
    fhome.mkdir()
    uhome.mkdir()
    ws.mkdir()
    monkeypatch.setenv("FARADAY_HOME", str(fhome))
    monkeypatch.setenv("HOME", str(uhome))
    return tmp_path, fhome, uhome, ws


def test_standing_grants_and_outward_approvals_http(hermetic_env) -> None:
    tmp_path, _fhome, uhome, _ws = hermetic_env
    cfg: dict[str, Any] = {"paths": {"data_dir": str(tmp_path / "data")}}
    store = WorkbenchStore(tmp_path / "workbench.db")
    wb = WorkbenchService(cfg, store=store, home=uhome)

    grant = wb.standing_grants.grant("send", "alice@example.com")
    card = build_approval_card(
        action_kind="send",
        recipients=["bob@example.com"],
        content="Hello Bob",
        summary="Send status email",
    )
    enqueued = wb.queue_outward_approval(card)

    sock = tmp_path / "ctrl.sock"
    tok = tmp_path / "ctrl.token"
    srv = make_server(cfg, socket_path=sock, token_path=tok, workbench=wb)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        # List standing grants
        status, data = _request(str(sock), srv.token, "GET", "/v1/workbench/standing-grants")
        assert status == 200
        assert data["ok"] is True
        assert [g["id"] for g in data["grants"]] == [grant["id"]]

        # Missing grant_id -> 400
        status, err = _request(str(sock), srv.token, "POST", "/v1/workbench/standing-grants/revoke", {})
        assert status == 400
        assert err["error"]["code"] == "missing_grant_id"

        # Revoke grant -> 200
        status, rev = _request(
            str(sock),
            srv.token,
            "POST",
            "/v1/workbench/standing-grants/revoke",
            {"grant_id": grant["id"]},
        )
        assert status == 200
        assert rev["revoked"] is True
        assert rev["grants"] == []

        # List outward approvals
        status, cards_resp = _request(str(sock), srv.token, "GET", "/v1/workbench/outward-approvals")
        assert status == 200
        assert len(cards_resp["cards"]) == 1
        assert cards_resp["cards"][0]["action_digest"] == enqueued["action_digest"]

        # Digest mismatch -> 409, card stays pending
        status, mismatch = _request(
            str(sock),
            srv.token,
            "POST",
            "/v1/workbench/outward-approvals/decide",
            {
                "card_id": enqueued["card_id"],
                "decision": "approve",
                "action_digest": "0" * 64,
            },
        )
        assert status == 409
        assert mismatch["error"]["code"] == "digest_mismatch"

        status, still_pending = _request(str(sock), srv.token, "GET", "/v1/workbench/outward-approvals")
        assert status == 200
        assert len(still_pending["cards"]) == 1

        # Matching digest + grant_standing -> 200
        status, decided = _request(
            str(sock),
            srv.token,
            "POST",
            "/v1/workbench/outward-approvals/decide",
            {
                "card_id": enqueued["card_id"],
                "decision": "approve",
                "grant_standing": True,
                "action_digest": enqueued["action_digest"],
            },
        )
        assert status == 200
        assert decided["ok"] is True
        assert decided["standing_granted"] is True

        status, after_cards = _request(str(sock), srv.token, "GET", "/v1/workbench/outward-approvals")
        assert status == 200
        assert after_cards["cards"] == []

        status, after_grants = _request(str(sock), srv.token, "GET", "/v1/workbench/standing-grants")
        assert status == 200
        assert len(after_grants["grants"]) == 1
        assert after_grants["grants"][0]["recipient"] == "bob@example.com"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_runtime_approval_digest_match_mismatch_and_backcompat(hermetic_env) -> None:
    tmp_path, _fhome, uhome, ws = hermetic_env
    cfg: dict[str, Any] = {
        "paths": {"data_dir": str(tmp_path / "data")},
        "workbench": {"runtime": {"provider": "ollama", "model": "qwen3:8b", "sandbox": "off"}},
    }
    store = WorkbenchStore(tmp_path / "workbench.db")

    model_call = {"count": 0}

    def fake_model_factory(_cfg, _agent):
        model_call["count"] += 1
        target_name = "note.txt" if model_call["count"] == 1 else "note2.txt"
        return _FakeModel(
            [
                ModelReply(
                    "",
                    [
                        {
                            "id": f"tc-{model_call['count']}",
                            "name": "fs_write",
                            "arguments": {"path": target_name, "content": "hello world"},
                        }
                    ],
                ),
                ModelReply(f"Wrote {target_name}.", []),
            ]
        )

    runtime = AgentRuntime(
        cfg,
        store=store,
        model_factory=fake_model_factory,
        gpu_sampler=_fake_gpu_sample,
        budget_path=tmp_path / "budget.json",
        approval_timeout_s=10.0,
    )
    wb = WorkbenchService(cfg, store=store, runtime=runtime, home=uhome)

    sock = tmp_path / "ctrl.sock"
    tok = tmp_path / "ctrl.token"
    srv = make_server(cfg, socket_path=sock, token_path=tok, workbench=wb)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        started = wb.start_run({"workspace": str(ws), "prompt": "Write note.txt", "perms": "manual"})
        run_id = started["run_id"]
        approval = _wait_for_pending_approval(runtime, run_id)
        digest = approval.get("action_digest")
        assert isinstance(digest, str) and len(digest) == 64

        events = runtime.events(run_id)["events"]
        approval_events = [e for e in events if e["kind"] == "run.approval"]
        assert approval_events and approval_events[0]["data"]["action_digest"] == digest

        # Mismatched digest via HTTP returns 409 and keeps approval pending
        status, bad = _request(
            str(sock),
            srv.token,
            "POST",
            f"/v1/workbench/runs/{run_id}/approvals/{approval['id']}",
            {"approved": True, "action_digest": "f" * 64},
        )
        assert status == 409
        assert bad["error"]["code"] == "digest_mismatch"
        assert _wait_for_pending_approval(runtime, run_id)["id"] == approval["id"]

        # Matching digest via HTTP succeeds and writes file
        status, good = _request(
            str(sock),
            srv.token,
            "POST",
            f"/v1/workbench/runs/{run_id}/approvals/{approval['id']}",
            {"approved": True, "action_digest": digest},
        )
        assert status == 200
        assert good["ok"] is True
        done = _wait_for_run_done(runtime, run_id)
        assert done["run"]["status"] == "succeeded"
        assert (ws / "note.txt").read_text(encoding="utf-8") == "hello world"

        # Backwards-compatible approve() without action_digest
        started2 = wb.start_run({"workspace": str(ws), "prompt": "Write note2.txt", "perms": "manual"})
        run_id2 = started2["run_id"]
        approval2 = _wait_for_pending_approval(runtime, run_id2)
        res2 = runtime.approve(run_id2, approval2["id"], True)
        assert res2["ok"] is True
        done2 = _wait_for_run_done(runtime, run_id2)
        assert done2["run"]["status"] == "succeeded"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_runtime_pre_execution_blocks_tampered_digest(hermetic_env) -> None:
    tmp_path, _fhome, _uhome, ws = hermetic_env
    cfg: dict[str, Any] = {
        "paths": {"data_dir": str(tmp_path / "data")},
        "workbench": {"runtime": {"provider": "ollama", "model": "qwen3:8b", "sandbox": "off"}},
    }
    store = WorkbenchStore(tmp_path / "workbench.db")

    def fake_model_factory(_cfg, _agent):
        return _FakeModel(
            [
                ModelReply(
                    "",
                    [
                        {
                            "id": "tc-1",
                            "name": "fs_write",
                            "arguments": {"path": "tampered.txt", "content": "original"},
                        }
                    ],
                ),
                ModelReply("Could not write due to digest mismatch.", []),
            ]
        )

    runtime = AgentRuntime(
        cfg,
        store=store,
        model_factory=fake_model_factory,
        gpu_sampler=_fake_gpu_sample,
        budget_path=tmp_path / "budget.json",
        approval_timeout_s=10.0,
    )
    started = runtime.start({"workspace": str(ws), "prompt": "Write tampered.txt", "perms": "manual"})
    run_id = started["run_id"]
    approval = _wait_for_pending_approval(runtime, run_id)

    # Simulate tampering with the stored action_digest in SQLite before execution
    row = store.connection().execute("SELECT payload FROM approvals WHERE id = ?", (approval["id"],)).fetchone()
    payload = json.loads(row["payload"])
    payload["action_digest"] = "1" * 64
    with store.transaction() as conn:
        conn.execute("UPDATE approvals SET payload = ? WHERE id = ?", (json.dumps(payload), approval["id"]))

    runtime.approve(run_id, approval["id"], True)
    done = _wait_for_run_done(runtime, run_id)
    assert not (ws / "tampered.txt").exists()
    tool_events = [e for e in done["events"] if e["kind"] == "run.tool"]
    assert tool_events
    assert tool_events[0]["data"]["result"]["ok"] is False
    assert "digest_mismatch" in tool_events[0]["data"]["result"]["error"]


def test_route_explanation_in_start_sse_and_inspect(hermetic_env, monkeypatch: pytest.MonkeyPatch) -> None:
    tmp_path, _fhome, _uhome, ws = hermetic_env
    monkeypatch.setenv("TEST_CLOUD_API_KEY", "sk-test-123")
    cfg: dict[str, Any] = {
        "paths": {"data_dir": str(tmp_path / "data")},
        "workbench": {"runtime": {"provider": "ollama", "model": "qwen3:8b", "sandbox": "off"}},
        "seats": {
            "chat_providers": {
                "local": {"provider": "ollama", "model": "qwen3:8b"},
                "cloud": {
                    "provider": "openai",
                    "model": "gpt-4o",
                    "base_url": "https://api.openai.com/v1",
                    "api_key_env": "TEST_CLOUD_API_KEY",
                    "allow_hosted": True,
                    "free_tier": True,
                },
            },
            "seats": {
                "local_desk": {"chat": ["chat:local"]},
                "cloud_desk": {"chat": ["chat:cloud"]},
            },
            "presets": {
                "auto": ["local_desk"],
                "fast": ["cloud_desk"],
                "private": ["local_desk"],
            },
        },
    }
    store = WorkbenchStore(tmp_path / "workbench.db")
    runtime = AgentRuntime(
        cfg,
        store=store,
        model_factory=lambda _c, _a: _FakeModel([ModelReply("Hello!", [])]),
        gpu_sampler=_fake_gpu_sample,
        budget_path=tmp_path / "budget.json",
    )

    # Local run
    res_local = runtime.start({"workspace": str(ws), "prompt": "Say hi", "route": "private"})
    assert res_local["route_explanation"]["data_boundary"] == "local"
    assert res_local["route_explanation"]["route"] == "private"
    assert "Data boundary: local" in res_local["route_banner"]
    done_local = _wait_for_run_done(runtime, res_local["run_id"])
    assert done_local["run"]["budget"]["route_explanation"] == res_local["route_explanation"]
    assert done_local["run"]["budget"]["route_banner"] == res_local["route_banner"]
    started_ev = [e for e in done_local["events"] if e["kind"] == "run.started"][0]
    assert started_ev["data"]["route_explanation"] == res_local["route_explanation"]
    assert started_ev["data"]["route_banner"] == res_local["route_banner"]

    # Hosted run
    res_cloud = runtime.start({"workspace": str(ws), "prompt": "Say hi", "route": "fast"})
    assert res_cloud["route_explanation"]["data_boundary"] == "external_cloud"
    assert res_cloud["route_explanation"]["target_provider"] == "openai"
    assert "Data boundary: external_cloud" in res_cloud["route_banner"]
    _wait_for_run_done(runtime, res_cloud["run_id"])

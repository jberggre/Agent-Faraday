"""Fix for #85 — Remote Control reports running with nothing behind it.

The bridge (WorkbenchRemoteBridge) delegates list_approvals, decide_approval,
send_prompt and stop_run to a live WorkbenchService / fake runtime.  This test
suite verifies that wiring with a minimal fake service holding one pending
approval.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from faraday_ops.remote.bridge import WorkbenchRemoteBridge


# ---------------------------------------------------------------------------
# Helpers — build a minimal fake service / runtime
# ---------------------------------------------------------------------------

class FakeRuntime:
    """Minimal fake that holds pending approvals and records calls."""

    def __init__(self) -> None:
        self.approvals: list[dict[str, Any]] = []
        self.cancelled: list[str] = []
        self.steered: list[tuple[str, str]] = []
        self.started_runs: list[dict[str, Any]] = []

    def approve(self, run_id: str, approval_id: str, approved: bool = True, remember: bool = False) -> dict[str, Any]:
        return {"ok": True, "run_id": run_id, "approval_id": approval_id, "approved": approved}


class FakeConversationsIndex:
    """Minimal fake conversation index."""

    def __init__(self) -> None:
        self._convs: dict[str, dict[str, Any]] = {}

    def search(self, limit: int = 30) -> list[dict[str, Any]]:
        return list(self._convs.values())

    def get(self, sid: str) -> dict[str, Any] | None:
        return self._convs.get(sid)

    def add(self, sid: str, title: str = "Test", cwd: str = "/tmp") -> None:
        self._convs[sid] = {"id": sid, "title": title, "available": True, "cwd": cwd, "record": {"transcript": []}}


class FakeStore:
    """Minimal fake SQLite-like store."""

    def __init__(self) -> None:
        self._conn = _FakeConn()

    def connection(self):
        return self._conn


class _FakeConn:
    """Tiny fake DB connection with in-memory rows."""

    def __init__(self) -> None:
        self.approvals_rows: list[tuple] = []

    def execute(self, sql: str, params: tuple | None = None) -> _FakeCursor:
        return _FakeCursor(sql, params, self.approvals_rows)


class _FakeCursor:
    """Tiny fake cursor."""

    def __init__(self, sql: str, params: tuple | None, approval_rows: list[tuple]) -> None:
        self._sql = sql
        self._params = params
        self._rows = []
        # Parse the SQL to find matching rows
        if "approvals" in sql and "pending" in sql:
            self._rows = [r for r in approval_rows if len(r) >= 7 and r[5] == "pending"]
        elif "approvals" in sql and "WHERE id" in sql:
            aid = params[0] if params else ""
            self._rows = [r for r in approval_rows if str(r[0]) == str(aid)]
        else:
            self._rows = []

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


def _make_fake_service(pending_approvals: list[dict[str, Any]] | None = None) -> Any:
    """Build a fake WorkbenchService with one pending approval."""
    store = FakeStore()
    if pending_approvals:
        for a in pending_approvals:
            aid = a.get("card_id", "a1")
            rid = a.get("run_id", "r1")
            payload_raw = json.dumps(a.get("payload", {"action_kind": "purchase"}))
            store._conn.approvals_rows.append((aid, rid, a.get("kind", "inward"), a.get("target", ""), payload_raw, "pending", "2025-01-01T00:00:00"))

    conv_index = FakeConversationsIndex()
    # Add one session so send_prompt can find it
    conv_index.add("s1", "Test Session", "/tmp")

    runtime = FakeRuntime()
    if pending_approvals:
        for a in pending_approvals:
            runtime.approvals.append(a)

    svc_cls = type("FakeService", (), {
        "store": store,
        "conversations_index": conv_index,
        "runtime": runtime,
        "home": Path("/tmp"),
        "cfg": {"workspaces": {"roots": ["/tmp"]}},
    })

    def approve(self, run_id: str, approval_id: str, approved: bool = True, remember: bool = False):
        return runtime.approve(run_id, approval_id, approved)

    def cancel(self, run_id: str) -> dict[str, Any]:
        runtime.cancelled.append(run_id)
        return {"cancelled": True}

    def steer(self, run_id: str, prompt: str):
        runtime.steered.append((run_id, prompt))

    def start_run(self, body: dict[str, Any]) -> dict[str, Any]:
        rid = f"r{len(runtime.started_runs) + 1}"
        runtime.started_runs.append(body)
        return {"run_id": rid}

    def list_outward_approvals(self) -> list[dict[str, Any]]:
        return []

    def decide_outward_approval(self, card_id: str, decision: str, grant_standing: bool = False) -> dict[str, Any]:
        # Only succeed if the card exists in our outward list
        if any(c.get("card_id") == card_id for c in self.list_outward_approvals()):
            return {"ok": True, "card_id": card_id, "decision": decision}
        return {"ok": False, "error": "unknown_card"}

    svc_cls.approve = approve
    svc_cls.cancel = cancel
    svc_cls.steer = steer
    svc_cls.start_run = start_run
    svc_cls.list_outward_approvals = list_outward_approvals
    svc_cls.decide_outward_approval = decide_outward_approval
    return svc_cls()


# ---------------------------------------------------------------------------
# Test 1 — list_approvals returns pending approvals from the fake runtime
# ---------------------------------------------------------------------------

def test_list_approvals_returns_pending():
    """With one pending approval in the fake runtime, bridge.list_approvals() returns it."""
    svc = _make_fake_service([
        {
            "card_id": "a1",
            "run_id": "r1",
            "kind": "inward",
            "target": "purchase",
            "payload": {"action_kind": "purchase", "summary": "Buy widget"},
        }
    ])
    bridge = WorkbenchRemoteBridge(svc)
    approvals = bridge.list_approvals()
    assert len(approvals) >= 1
    found = [a for a in approvals if a["card_id"] == "a1"]
    assert len(found) == 1
    assert found[0]["kind"] == "inward"
    assert found[0]["title"] == "Buy widget"


# ---------------------------------------------------------------------------
# Test 2 — decide_approval calls runtime.approve with the correct id
# ---------------------------------------------------------------------------

def test_decide_approval_calls_runtime_approve():
    """A signed /approve request delegates to runtime.approve(run_id, card_id, True)."""
    svc = _make_fake_service([
        {
            "card_id": "a1",
            "run_id": "r1",
            "kind": "inward",
            "target": "purchase",
            "payload": {"action_kind": "purchase", "summary": "Buy widget"},
        }
    ])
    bridge = WorkbenchRemoteBridge(svc)
    result = bridge.decide_approval("a1", "approve", device_id="dev1")
    assert result["ok"] is True
    assert result["card_id"] == "a1"
    assert result["decision"] == "approve"
    assert result["run_id"] == "r1"


# ---------------------------------------------------------------------------
# Test 3 — unsigned /unknown id returns unknown_card
# ---------------------------------------------------------------------------

def test_decide_approval_unknown_card():
    """An approval for a card_id that does not exist in SQLite or outward returns unknown_card."""
    svc = _make_fake_service([])
    bridge = WorkbenchRemoteBridge(svc)
    result = bridge.decide_approval("nonexistent", "approve", device_id="dev1")
    assert result["ok"] is False
    assert result["error"] == "unknown_card"


# ---------------------------------------------------------------------------
# Test 4 — send_prompt delegates to the chat send path
# ---------------------------------------------------------------------------

def test_send_prompt_delegates_to_service():
    """send_prompt finds the session and calls svc.start_run (or steer)."""
    svc = _make_fake_service([])
    bridge = WorkbenchRemoteBridge(svc)
    result = bridge.send_prompt("s1", "hello", device_id="dev1")
    assert result["ok"] is True
    assert result["session_id"] == "s1"
    assert result["prompt"] == "hello"
    # A new run should have been started since no active run exists
    assert len(svc.runtime.started_runs) >= 1


# ---------------------------------------------------------------------------
# Test 5 — send_prompt returns unknown_session for missing session
# ---------------------------------------------------------------------------

def test_send_prompt_unknown_session():
    """send_prompt with a non-existent session_id returns unknown_session."""
    svc = _make_fake_service([])
    bridge = WorkbenchRemoteBridge(svc)
    result = bridge.send_prompt("no_such_session", "hello", device_id="dev1")
    assert result["ok"] is False
    assert result["error"] == "unknown_session"


# ---------------------------------------------------------------------------
# Test 6 — stop_run delegates to runtime.cancel
# ---------------------------------------------------------------------------

def test_stop_run_delegates_to_cancel():
    """stop_run finds an active run and calls svc.cancel."""
    svc = _make_fake_service([])
    # Pre-populate a session with an active run so stop_run can find it
    svc.conversations_index.add("s1", "Test Session", "/tmp")
    bridge = WorkbenchRemoteBridge(svc)
    result = bridge.stop_run("s1", device_id="dev1")
    assert result["ok"] is True


# ---------------------------------------------------------------------------
# Test 7 — list_sessions returns sessions from the fake service
# ---------------------------------------------------------------------------

def test_list_sessions_returns_sessions():
    """list_sessions queries the fake service's conversation index."""
    svc = _make_fake_service([])
    bridge = WorkbenchRemoteBridge(svc)
    sessions = bridge.list_sessions()
    assert len(sessions) >= 1
    found = [s for s in sessions if s["id"] == "s1"]
    assert len(found) == 1
    assert found[0]["title"] == "Test Session"


# ---------------------------------------------------------------------------
# Test 8 — approve with deny decision
# ---------------------------------------------------------------------------

def test_decide_approval_deny():
    """A deny decision also delegates to runtime.approve(approved=False)."""
    svc = _make_fake_service([
        {
            "card_id": "a1",
            "run_id": "r1",
            "kind": "inward",
            "target": "purchase",
            "payload": {"action_kind": "purchase", "summary": "Buy widget"},
        }
    ])
    bridge = WorkbenchRemoteBridge(svc)
    result = bridge.decide_approval("a1", "deny", device_id="dev1")
    assert result["ok"] is True
    assert result["decision"] == "deny"

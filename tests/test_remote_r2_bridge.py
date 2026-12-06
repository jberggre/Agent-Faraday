"""R2: Real WorkbenchRemoteBridge over sessions, D4 approval cards, run stop, and D6 proactive pings."""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from faraday_ops import proactive_pings, session as session_mod
from faraday_ops.remote.crypto import generate_p256_keypair, sign_p256
from faraday_ops.remote.manager import RemoteManager
from faraday_ops.safety.approvals import build_approval_card
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.store import WorkbenchStore


def _make_assertion(passkey_priv, *, rp_id: str, nonce: str, origin: str, cred_id: str = "cred-r2", sign_count: int = 1) -> dict[str, str]:
    auth_data = hashlib.sha256(rp_id.encode("utf-8")).digest() + bytes([0x05]) + int(sign_count).to_bytes(4, "big")
    client_data = json.dumps({"type": "webauthn.get", "challenge": nonce, "origin": origin}).encode("utf-8")
    sig_b64 = sign_p256(passkey_priv, auth_data + hashlib.sha256(client_data).digest())
    return {
        "credential_id": cred_id,
        "authenticator_data": base64.b64encode(auth_data).decode("ascii"),
        "client_data_json": base64.b64encode(client_data).decode("ascii"),
        "signature": sig_b64,
    }


def _make_service(tmp_path: Path) -> tuple[WorkbenchService, Path, str]:
    ws = tmp_path / "workspace"
    ws.mkdir()
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    db_path = tmp_path / "workbench.db"
    store = WorkbenchStore(db_path)
    store.migrate()
    conv = ConversationIndex(store, sessions_dir=sessions_dir)

    sid = session_mod.new_session_id()
    rec = {
        "format": session_mod.SESSION_FORMAT,
        "id": sid,
        "title": "Real host session",
        "cwd": str(ws),
        "updated_at": datetime.now(UTC).isoformat(),
        "transcript": [
            {"role": "user", "content": "Check the build status"},
            {"role": "assistant", "content": "All tests are green so far."},
        ],
    }
    session_mod.save_session(rec, directory=sessions_dir)
    conv.rebuild()

    cfg = {
        "paths": {"data_dir": str(tmp_path / "data")},
        "remote": {"enabled": False, "port": 0},
        "notifications": {"quiet_hours": "", "proactive_pings": {"enabled": True}},
        "workspaces": {"roots": [str(tmp_path)]},
    }
    svc = WorkbenchService(cfg, store=store, conversations=conv, home=tmp_path)
    return svc, ws, sid


def test_workbench_service_remote_manager_uses_real_bridge_with_live_sessions(tmp_path: Path):
    svc, _ws, sid = _make_service(tmp_path)
    mgr = svc._remote_manager()
    sessions = mgr.bridge.list_sessions()
    assert len(sessions) == 1
    assert sessions[0]["id"] == sid
    assert sessions[0]["title"] == "Real host session"
    assert len(sessions[0]["messages"]) == 2
    assert sessions[0]["messages"][0]["role"] == "user"
    assert "build status" in sessions[0]["messages"][0]["text"]


def test_real_bridge_send_prompt_and_stop_run_call_workbench_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc, ws, sid = _make_service(tmp_path)
    mgr = svc._remote_manager()

    started: list[dict] = []
    cancelled: list[str] = []

    def fake_start_run(body: dict):
        started.append(dict(body))
        run_id = "run-r2-live"
        with svc.store.transaction() as conn:
            now = datetime.now(UTC).isoformat()
            conn.execute(
                "INSERT INTO runs (id, session_id, workspace, agent, mode, perms, status, prompt, created_at, updated_at) "
                "VALUES (?, ?, ?, 'builder', 'build', 'smart', 'running', ?, ?, ?)",
                (run_id, sid, str(ws), body["prompt"], now, now),
            )
        return {"ok": True, "run_id": run_id, "session_id": sid, "status": "running"}

    def fake_cancel(run_id: str):
        cancelled.append(run_id)
        with svc.store.transaction() as conn:
            conn.execute("UPDATE runs SET status = 'cancelled' WHERE id = ?", (run_id,))
        return {"ok": True, "cancelled": True, "run": {"id": run_id, "status": "cancelled"}}

    monkeypatch.setattr(svc, "start_run", fake_start_run)
    monkeypatch.setattr(svc, "cancel", fake_cancel)

    # Unknown session fails cleanly
    missing = mgr.bridge.send_prompt("fs-000000000000", "Hello", device_id="phone-1")
    assert missing["ok"] is False

    # Real session -> calls svc.start_run with session_id and prompt
    res = mgr.bridge.send_prompt(sid, "Run unit tests", device_id="phone-1")
    assert res["ok"] is True
    assert res["run_id"] == "run-r2-live"
    assert started and started[0]["session_id"] == sid and started[0]["prompt"] == "Run unit tests"

    # Stop -> calls real svc.cancel(run_id)
    stop_res = mgr.bridge.stop_run(sid, device_id="phone-1")
    assert stop_res["ok"] is True
    assert stop_res["stopped"] is True
    assert cancelled == ["run-r2-live"]


def test_real_bridge_connects_runtime_and_d4_approvals_and_never_grants_standing_for_forbidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    svc, ws, sid = _make_service(tmp_path)
    mgr = svc._remote_manager()

    # 1. Insert a live pending runtime approval in SQLite approvals table
    now = datetime.now(UTC).isoformat()
    run_id = "run-ap-1"
    with svc.store.transaction() as conn:
        conn.execute(
            "INSERT INTO runs (id, session_id, workspace, agent, mode, perms, status, prompt, created_at, updated_at) "
            "VALUES (?, ?, ?, 'builder', 'build', 'smart', 'awaiting_approval', 'deploy', ?, ?)",
            (run_id, sid, str(ws), now, now),
        )
        conn.execute(
            "INSERT INTO approvals (id, run_id, kind, target, payload, status, created_at, expires_at) "
            "VALUES (?, ?, 'shell', 'pytest -q', ?, 'pending', ?, ?)",
            ("ap-rt-1", run_id, json.dumps({"tool": "shell_run", "reason": "run tests"}), now, now),
        )

    # 2. Queue D4 outward cards: a normal 'send' card AND forbidden 'purchase', 'create_account', 'delete' cards
    send_card = build_approval_card(
        action_kind="send",
        recipients=["alice@example.com"],
        content="Weekly update draft",
        summary="Send weekly email",
        approval_id="ap-d4-send",
    )
    purchase_card = build_approval_card(
        action_kind="purchase",
        recipients=["store@example.com"],
        content="Buy adapter",
        item="USB-C adapter",
        store="Parts Shop",
        total_with_fees="$19.99",
        payment_method="Virtual card",
        approval_id="ap-d4-buy",
    )
    delete_card = build_approval_card(
        action_kind="delete",
        recipients=["repo@example.com"],
        content="Delete archive",
        approval_id="ap-d4-del",
    )
    create_card = build_approval_card(
        action_kind="create_account",
        recipients=["newsite@example.com"],
        content="Register account",
        approval_id="ap-d4-acct",
    )
    for card in (send_card, purchase_card, delete_card, create_card):
        svc.queue_outward_approval(card)

    listed = {a["card_id"]: a for a in mgr.bridge.list_approvals()}
    assert "ap-rt-1" in listed
    assert "ap-d4-send" in listed and listed["ap-d4-send"]["allow_dont_ask_again"] is True
    assert "ap-d4-buy" in listed and listed["ap-d4-buy"]["allow_dont_ask_again"] is False
    assert "ap-d4-del" in listed and listed["ap-d4-del"]["allow_dont_ask_again"] is False
    assert "ap-d4-acct" in listed and listed["ap-d4-acct"]["allow_dont_ask_again"] is False

    # Approving a runtime approval goes through WorkbenchService.approve (same path as App)
    app_calls: list[tuple[str, str, bool]] = []

    def fake_approve(rid: str, aid: str, approved: bool, **kwargs):
        app_calls.append((rid, aid, approved))
        with svc.store.transaction() as conn:
            conn.execute("UPDATE approvals SET status = ? WHERE id = ?", ("approved" if approved else "denied", aid))
        return {"ok": True, "approved": approved, "run_id": rid, "approval_id": aid}

    monkeypatch.setattr(svc, "approve", fake_approve)

    rt_res = mgr.bridge.decide_approval("ap-rt-1", "approve", device_id="phone-1")
    assert rt_res["ok"] is True
    assert app_calls == [(run_id, "ap-rt-1", True)]

    # Approving forbidden D4 cards with grant_standing=True NEVER creates a standing grant!
    for cid, kind in (("ap-d4-buy", "purchase"), ("ap-d4-del", "delete"), ("ap-d4-acct", "create_account")):
        res = mgr.bridge.decide_approval(cid, "approve", device_id="phone-1", grant_standing=True)
        assert res["ok"] is True
        assert res.get("standing_granted") is False
        assert svc.standing_grants.is_granted(kind, "store@example.com") is False

    # Denying a D4 send card removes it and never grants standing approval
    deny_res = mgr.bridge.decide_approval("ap-d4-send", "deny", device_id="phone-1", grant_standing=True)
    assert deny_res["ok"] is True
    assert deny_res["decision"] == "deny"
    assert svc.standing_grants.is_granted("send", "alice@example.com") is False


def test_proactive_pings_hook_delivers_to_open_remote_gateway_and_unregisters_on_close(tmp_path: Path):
    cfg = {
        "paths": {"data_dir": str(tmp_path / "data")},
        "remote": {"enabled": True, "port": 0},
        "notifications": {"quiet_hours": "", "proactive_pings": {"enabled": True}},
    }
    mgr = RemoteManager(
        data_dir=tmp_path / "data",
        cfg=cfg,
        tailscale_detector=lambda: {"available": True, "ip": "100.80.1.2", "magicdns": "host.tail.ts.net"},
    )
    dev_priv, dev_pub = generate_p256_keypair()
    pk_priv, pk_pub = generate_p256_keypair()
    _ = pk_priv
    try:
        st = mgr.open_gateway(host="127.0.0.1", port=0, allow_loopback=True)
        base = st["url"]
        qr = mgr.create_pairing_qr()
        att = mgr.store.begin_phone_pairing(
            pairing_token=qr["pairing_token"],
            device_name="pixel",
            public_key=dev_pub,
            passkey_credential_id="cred-ping-1",
            passkey_public_key=pk_pub,
        )
        issued = mgr.store.confirm_pairing(att["attempt_id"], att["confirm_digits"])
        token = issued["device_token"]
        did = issued["device_id"]

        # Open an SSE stream to prove D6 send_proactive_ping arrives live on the gateway!
        sp = urlsplit(base)
        nonce_req = urllib.request.Request(
            base + "/auth/nonce",
            data=b"{}",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}", "Origin": f"{sp.scheme}://{sp.netloc}"},
            method="POST",
        )
        with urllib.request.urlopen(nonce_req, timeout=5) as resp:
            nonce_info = json.loads(resp.read())
        stream_sig = sign_p256(dev_priv, f"events:{did}:{nonce_info['nonce']}".encode())

        received: list[str] = []
        done = threading.Event()

        def _reader():
            req = urllib.request.Request(
                base + "/events",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Device-Nonce-Id": nonce_info["nonce_id"],
                    "X-Device-Signature": stream_sig,
                },
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                for raw_line in r:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if line:
                        received.append(line)
                    if "Backup finished" in line:
                        break
            done.set()

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        time.sleep(0.15)

        # Call D6 send_proactive_ping with NO explicit push_callback -> MUST reach open gateway!
        ping_res = proactive_pings.send_proactive_ping(
            "finished",
            title="Backup finished",
            detail="3 repos archived",
            cfg=cfg,
            now=datetime(2026, 12, 5, 14, 0, tzinfo=UTC),
        )
        assert ping_res["sent"] is True
        assert done.wait(timeout=3.0), f"D6 ping never arrived on SSE stream: {received}"
        joined = "\n".join(received)
        assert "event: ping" in joined
        assert "Backup finished" in joined
    finally:
        mgr.close_gateway()

    # After close_gateway, hook MUST be unregistered so no_channel holds when no Telegram env is set
    assert mgr.push_proactive_ping not in proactive_pings._active_push_hooks()

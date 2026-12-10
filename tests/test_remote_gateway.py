"""RC2: Dedicated Remote Control HTTP/SSE gateway security, TLS, proof-of-possession, and lifecycle tests."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from faraday_ops.remote.crypto import generate_p256_keypair, sign_p256
from faraday_ops.remote.gateway import RemoteBridge, RemoteGateway
from faraday_ops.remote.store import RemoteDeviceStore


def _make_webauthn_assertion(
    priv,
    *,
    nonce: str,
    origin: str,
    credential_id: str = "",
    flags: int = 0x05,
    sign_count: int = 1,
    rp_id: str | None = None,
) -> dict[str, str]:
    if rp_id is None:
        from urllib.parse import urlsplit
        rp_id = (urlsplit(origin).hostname or "localhost").lower()
    rp_id_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    auth_data = rp_id_hash + bytes([flags]) + (sign_count).to_bytes(4, "big")
    client_data = json.dumps({
        "type": "webauthn.get",
        "challenge": nonce,
        "origin": origin,
    }).encode("utf-8")
    sig_b64 = sign_p256(priv, auth_data + hashlib.sha256(client_data).digest())
    return {
        "credential_id": credential_id,
        "authenticator_data": base64.b64encode(auth_data).decode("ascii"),
        "client_data_json": base64.b64encode(client_data).decode("ascii"),
        "signature": sig_b64,
    }


def _req(
    url: str,
    *,
    method: str = "GET",
    body: dict | bytes | None = None,
    headers: dict[str, str] | None = None,
    origin: str | None = "AUTO",
) -> tuple[int, dict[str, str], bytes]:
    hdrs = dict(headers or {})
    data: bytes | None = None
    if isinstance(body, dict):
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif isinstance(body, bytes):
        data = body
    if method == "POST" and origin == "AUTO":
        from urllib.parse import urlsplit

        sp = urlsplit(url)
        hdrs.setdefault("Origin", f"{sp.scheme}://{sp.netloc}")
    elif origin is not None and origin != "AUTO":
        hdrs["Origin"] = origin
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()


def _raw_status(host: str, port: int, request: str) -> int:
    """Send a whole request in one write and return the response's status code.

    urllib sends a chunked body in writes after the headers; the gateway refuses
    Transfer-Encoding from the headers alone and closes, so a later write could fail
    with a broken pipe (1 run in 8 measured on 2026-12-10).
    """
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.sendall(request.encode("ascii"))
        response = b""
        while b"\r\n" not in response:
            chunk = sock.recv(4096)
            if not chunk:
                break
            response += chunk
    return int(response.split(b" ", 2)[1])


def _signed_post(
    base: str,
    path: str,
    payload: dict,
    *,
    token: str,
    priv_key,
) -> tuple[int, dict[str, str], bytes]:
    raw = json.dumps(payload).encode("utf-8")
    body_hash = hashlib.sha256(raw).hexdigest()
    msg = f"POST:{path}:{payload['counter']}:{payload['nonce']}:{body_hash}".encode()
    sig = sign_p256(priv_key, msg)
    return _req(
        base + path,
        method="POST",
        body=raw,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "X-Device-Signature": sig,
        },
    )


def test_gateway_refuses_wildcard_lan_and_plaintext_tailscale_without_tls(tmp_path: Path):
    store = RemoteDeviceStore(tmp_path / "devices.json")
    bridge = RemoteBridge()
    for bad in ("0.0.0.0", "::", "192.168.1.10", "8.8.8.8"):
        with pytest.raises(ValueError, match="Tailscale|loopback|refused"):
            RemoteGateway(store, bridge, host=bad, port=0)

    # Non-loopback Tailscale address without TLS cert+key MUST be refused!
    with pytest.raises(ValueError, match="TLS"):
        RemoteGateway(store, bridge, host="100.80.1.2", port=0, allow_loopback=False)


def test_gateway_route_allowlist_host_origin_query_framing_and_size_caps(tmp_path: Path):
    store = RemoteDeviceStore(tmp_path / "devices.json")
    bridge = RemoteBridge()
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    (static_dir / "pair.html").write_text("<!doctype html><html><body>Pair</body></html>", encoding="utf-8")

    gw = RemoteGateway(store, bridge, host="127.0.0.1", port=0, static_dir=static_dir)
    host, port = gw.start()
    base = f"http://{host}:{port}"
    try:
        # Unknown routes are 404 with strict security headers
        for path in ("/v1/workbench/settings", "/admin", "/../secrets.env", "/control"):
            code, hdrs, _ = _req(base + path)
            assert code == 404
            assert "unsafe-inline" not in hdrs.get("content-security-policy", "")
            assert hdrs.get("x-content-type-options") == "nosniff"
            assert hdrs.get("x-frame-options") == "DENY"

        # Spoofed Host header (DNS rebinding) refused with 403
        code_host, _, _ = _req(base + "/pair", headers={"Host": "evil.example.com:8790"})
        assert code_host == 403

        # ANY query string refused with 400
        code_q1, _, _ = _req(base + "/whoami?token=secret123")
        assert code_q1 == 400
        code_q2, _, _ = _req(base + "/pair?t=secret123")
        assert code_q2 == 400

        # Missing Origin on POST refused with 403
        code_no_orig, _, _ = _req(
            base + "/pair/start",
            method="POST",
            body={"pairing_token": "x", "device_name": "p", "public_key": "k"},
            origin=None,
        )
        assert code_no_orig == 403

        # Cross-origin POST refused with 403; wrong scheme Origin refused with 403
        code_orig, _, _ = _req(
            base + "/pair/start",
            method="POST",
            body={"pairing_token": "x", "device_name": "p", "public_key": "k"},
            origin="https://evil.example.com",
        )
        assert code_orig == 403

        code_scheme, _, _ = _req(
            base + "/pair/start",
            method="POST",
            body={"pairing_token": "x", "device_name": "p", "public_key": "k"},
            origin=f"https://{host}:{port}",
        )
        assert code_scheme == 403

        # Transfer-Encoding refused with 400
        code_te = _raw_status(
            host,
            port,
            "POST /pair/start HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Origin: http://{host}:{port}\r\n"
            "Content-Type: application/json\r\n"
            "Transfer-Encoding: chunked\r\n\r\n"
            "2\r\n{}\r\n0\r\n\r\n",
        )
        assert code_te == 400

        # Oversized body (> 16 KiB) refused with 413
        code_big, _, _ = _req(
            base + "/pair/start",
            method="POST",
            body=b"{" + (b"a" * 20_000) + b"}",
            headers={"Content-Type": "application/json"},
        )
        assert code_big == 413

        # Static allowlist serves pair.html with strict CSP
        code_pair, hdrs_pair, body_pair = _req(base + "/pair")
        assert code_pair == 200 and b"Pair" in body_pair
        assert "default-src 'self'" in hdrs_pair.get("content-security-policy", "")
        assert "unsafe-inline" not in hdrs_pair.get("content-security-policy", "")
    finally:
        gw.close()


def test_gateway_full_cryptographic_pairing_signed_commands_unlock_and_sse_revoke(tmp_path: Path):
    store = RemoteDeviceStore(tmp_path / "devices.json")
    bridge = RemoteBridge(
        sessions=[{"id": "sess-1", "title": "Main chat", "status": "idle", "messages": []}],
        approvals=[{"card_id": "card-1", "kind": "send", "title": "Send draft", "recipients": ["a@example.com"], "content": "Hello"}],
    )
    gw = RemoteGateway(store, bridge, host="127.0.0.1", port=0, heartbeat_s=0.2)
    host, port = gw.start()
    base = f"http://{host}:{port}"
    priv, pub_b64 = generate_p256_keypair()
    pk_priv, pk_pub = generate_p256_keypair()
    cred_id = secrets.token_hex(16)
    try:
        # 1. Host creates pairing QR; phone submits pairing token + real P-256 public key + WebAuthn registration
        from tests.test_remote_security_fixes import make_webauthn_registration

        pairing = store.create_pairing(host_url=base)
        reg = make_webauthn_registration(
            pk_pub, rp_id=host, origin=base, pairing_token=pairing["pairing_token"], cred_id_bytes=cred_id.encode("utf-8")
        )
        cred_id = reg["passkey_credential_id"]
        code, _, raw = _req(
            base + "/pair/start",
            method="POST",
            body={
                "pairing_token": pairing["pairing_token"],
                "device_name": "owner-phone",
                "public_key": pub_b64,
                **reg,
            },
        )
        assert code == 200
        started = json.loads(raw)
        attempt_id = started["attempt_id"]
        digits = started["confirm_digits"]

        # Before host confirms, /pair/status is pending and returns no token
        code_p, _, raw_p = _req(base + "/pair/status", headers={"X-Pairing-Attempt": attempt_id})
        assert code_p == 200 and json.loads(raw_p)["status"] == "pending"
        assert "device_token" not in json.loads(raw_p)

        # 2. Host confirms 6 digits -> phone picks up device_token ONCE
        store.confirm_pairing(attempt_id, digits)
        code_c, _, raw_c = _req(base + "/pair/status", headers={"X-Pairing-Attempt": attempt_id})
        assert code_c == 200
        confirmed = json.loads(raw_c)
        assert confirmed["status"] == "confirmed"
        token = confirmed["device_token"]
        device_id = confirmed["device_id"]
        assert token

        # Second pickup must NOT hand out the token again
        code_c2, _, raw_c2 = _req(base + "/pair/status", headers={"X-Pairing-Attempt": attempt_id})
        assert code_c2 == 200 and "device_token" not in json.loads(raw_c2)

        auth = {"Authorization": f"Bearer {token}"}

        # 3. Whoami works with Bearer auth; /sessions REQUIRES device-key PoP nonce signature!
        code_w, _, raw_w = _req(base + "/whoami", headers=auth)
        assert code_w == 200 and json.loads(raw_w)["device"]["device_id"] == device_id
        code_s_unauth, _, _ = _req(base + "/sessions", headers=auth)
        assert code_s_unauth == 401
        code_sn, _, raw_sn = _req(base + "/auth/nonce", method="POST", body={}, headers=auth)
        assert code_sn == 200
        sn = json.loads(raw_sn)
        sessions_sig = sign_p256(priv, f"sessions:{device_id}:{sn['nonce']}".encode())
        code_s, _, raw_s = _req(
            base + "/sessions",
            headers={**auth, "X-Device-Nonce-Id": sn["nonce_id"], "X-Device-Signature": sessions_sig},
        )
        assert code_s == 200 and json.loads(raw_s)["sessions"][0]["id"] == "sess-1"

        # 4. Unsigned /send is rejected with 401 (stolen bearer token alone is NOT enough!)
        code_unsigned, _, _ = _req(
            base + "/send",
            method="POST",
            body={"session_id": "sess-1", "prompt": "Stolen token", "counter": 1, "nonce": "n-0"},
            headers=auth,
        )
        assert code_unsigned == 401

        # Signed /send succeeds, replay rejected with 409
        code_send, _, _ = _signed_post(
            base, "/send", {"session_id": "sess-1", "prompt": "Check status", "counter": 1, "nonce": "n-1"},
            token=token, priv_key=priv,
        )
        assert code_send == 200
        code_rep, _, _ = _signed_post(
            base, "/send", {"session_id": "sess-1", "prompt": "Replay", "counter": 1, "nonce": "n-2"},
            token=token, priv_key=priv,
        )
        assert code_rep == 409

        # 5. Approve WITHOUT fresh unlock fails with 403 + challenge; dummy assertion ALSO fails with 403!
        code_ap0, _, raw_ap0 = _signed_post(
            base, "/approve", {"card_id": "card-1", "counter": 2, "nonce": "n-3"},
            token=token, priv_key=priv,
        )
        assert code_ap0 == 403
        ch = json.loads(raw_ap0)["challenge"]

        code_dummy, _, raw_dummy = _signed_post(
            base,
            "/approve",
            {
                "card_id": "card-1",
                "counter": 3,
                "nonce": "n-3b",
                "unlock_challenge_id": ch["challenge_id"],
                "unlock_assertion": "biometric-ok",
            },
            token=token,
            priv_key=priv,
        )
        assert code_dummy == 403
        ch2 = json.loads(raw_dummy)["challenge"]

        # Approve WITH real WebAuthn UP+UV passkey assertion over unlock challenge succeeds!
        unlock_assertion = _make_webauthn_assertion(pk_priv, nonce=ch2["nonce"], origin=base, credential_id=cred_id, flags=0x05)
        code_ap1, _, raw_ap1 = _signed_post(
            base,
            "/approve",
            {
                "card_id": "card-1",
                "counter": 4,
                "nonce": "n-4",
                "unlock_challenge_id": ch2["challenge_id"],
                "unlock_assertion": unlock_assertion,
            },
            token=token,
            priv_key=priv,
        )
        assert code_ap1 == 200
        assert json.loads(raw_ap1)["decision"] == "approve"

        # 6. /events WITHOUT device-key nonce signature is rejected with 401!
        code_ev_unauth, _, _ = _req(base + "/events", headers=auth)
        assert code_ev_unauth == 401

        # Request single-use stream nonce and sign it -> SSE opens, gets snapshot + D6 ping, closes on revoke
        code_n, _, raw_n = _req(base + "/auth/nonce", method="POST", body={}, headers=auth)
        assert code_n == 200
        nonce_info = json.loads(raw_n)
        stream_sig = sign_p256(priv, f"events:{device_id}:{nonce_info['nonce']}".encode())

        received: list[str] = []
        stream_done = threading.Event()

        def _read_sse() -> None:
            req = urllib.request.Request(
                base + "/events",
                headers={
                    **auth,
                    "X-Device-Nonce-Id": nonce_info["nonce_id"],
                    "X-Device-Signature": stream_sig,
                },
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if line:
                        received.append(line)
            stream_done.set()

        t = threading.Thread(target=_read_sse, daemon=True)
        t.start()
        time.sleep(0.15)
        notified = gw.push_proactive_ping({"kind": "finished", "title": "Nightly report", "detail": "Ready"})
        assert notified >= 1
        time.sleep(0.15)
        gw.revoke_device(device_id)
        assert stream_done.wait(timeout=2.5), "SSE stream did not close promptly on revoke"
        joined = "\n".join(received)
        assert "event: snapshot" in joined
        assert "event: ping" in joined
        assert "Nightly report" in joined

        # Revoked token is immediately rejected
        code_rev, _, _ = _req(base + "/whoami", headers=auth)
        assert code_rev == 401
    finally:
        gw.close()


def test_gateway_rate_limits_pairing_and_blocks_shared_device_approvals_and_denies(tmp_path: Path):
    store = RemoteDeviceStore(tmp_path / "devices.json")
    bridge = RemoteBridge(
        approvals=[{"card_id": "card-s", "kind": "send", "title": "Send", "recipients": ["x@example.com"], "content": "Hi"}]
    )
    gw = RemoteGateway(store, bridge, host="127.0.0.1", port=0)
    host, port = gw.start()
    base = f"http://{host}:{port}"
    priv, pub_b64 = generate_p256_keypair()
    pk_priv2, pk_pub2 = generate_p256_keypair()
    try:
        statuses = []
        for _ in range(6):
            code, _, _ = _req(
                base + "/pair/start",
                method="POST",
                body={"pairing_token": "wrong", "device_name": "attacker", "public_key": pub_b64, "passkey_credential_id": secrets.token_hex(16), "passkey_public_key": pk_pub2},
            )
            statuses.append(code)
        assert statuses[-1] == 429

        # Shared device sees NO approvals (even with valid PoP) and can NEITHER approve NOR deny
        p = store.create_pairing(host_url=base)
        pk_priv3, pk_pub3 = generate_p256_keypair()
        att = store.begin_phone_pairing(pairing_token=p["pairing_token"], device_name="shared-tablet", public_key=pub_b64, passkey_credential_id=secrets.token_hex(16), passkey_public_key=pk_pub3)
        issued = store.confirm_pairing(att["attempt_id"], att["confirm_digits"], kind="shared")
        token = issued["device_token"]
        did = issued["device_id"]

        code_sn2, _, raw_sn2 = _req(base + "/auth/nonce", method="POST", body={}, headers={"Authorization": f"Bearer {token}"})
        sn2 = json.loads(raw_sn2)
        sig_s2 = sign_p256(priv, f"sessions:{did}:{sn2['nonce']}".encode())
        code_s, _, raw_s = _req(
            base + "/sessions",
            headers={"Authorization": f"Bearer {token}", "X-Device-Nonce-Id": sn2["nonce_id"], "X-Device-Signature": sig_s2},
        )
        assert code_s == 200 and json.loads(raw_s)["approvals"] == []

        ch = store.issue_unlock_challenge(did)
        sig_unlock = sign_p256(priv, f"unlock:{did}:{ch['challenge_id']}:{ch['nonce']}".encode())
        code_ap, _, _ = _signed_post(
            base,
            "/approve",
            {"card_id": "card-s", "counter": 1, "nonce": "ns-1", "unlock_challenge_id": ch["challenge_id"], "unlock_assertion": sig_unlock},
            token=token,
            priv_key=priv,
        )
        assert code_ap == 403

        code_dn, _, _ = _signed_post(
            base,
            "/deny",
            {"card_id": "card-s", "counter": 2, "nonce": "ns-2"},
            token=token,
            priv_key=priv,
        )
        assert code_dn == 403
    finally:
        gw.close()

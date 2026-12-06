"""Remediation tests for DeepSeek Pass 1 security review findings (HIGH-1/2, MEDIUM-1/2/3, LOW-6/7/9)."""
from __future__ import annotations

import base64
import hashlib
import json
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from faraday_ops.remote.crypto import (
    generate_p256_keypair,
    sign_p256,
    validate_p256_spki_b64,
    verify_webauthn_registration,
)
from faraday_ops.remote.gateway import RemoteBridge, RemoteGateway
from faraday_ops.remote.store import PairingError, RemoteDeviceStore
from faraday_ops.safety.approvals import StandingGrantStore, can_offer_dont_ask_again


def _encode_cbor_bstr(b: bytes) -> bytes:
    n = len(b)
    if n < 24:
        return bytes([0x40 | n]) + b
    if n < 256:
        return bytes([0x58, n]) + b
    return bytes([0x59]) + n.to_bytes(2, "big") + b


def _encode_cbor_tstr(s: str) -> bytes:
    b = s.encode("utf-8")
    n = len(b)
    if n < 24:
        return bytes([0x60 | n]) + b
    return bytes([0x78, n]) + b


def _make_cose_p256(spki_b64: str) -> bytes:
    der = base64.b64decode(spki_b64)
    x_bytes, y_bytes = der[-64:-32], der[-32:]
    return (
        b"\xa5"
        b"\x01\x02"
        b"\x03\x26"
        b"\x20\x01"
        b"\x21\x58\x20" + x_bytes
        + b"\x22\x58\x20" + y_bytes
    )


def make_webauthn_registration(
    spki_b64: str,
    *,
    rp_id: str,
    origin: str,
    pairing_token: str,
    cred_id_bytes: bytes = b"cred-bytes-0001",
    flags: int = 0x45,  # UP(0x01) | UV(0x04) | AT(0x40)
    fmt: str = "none",
    cross_origin: bool = False,
) -> dict[str, str]:
    rp_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    aaguid = bytes(16)
    cose_key = _make_cose_p256(spki_b64)
    auth_data = (
        rp_hash
        + bytes([flags])
        + (0).to_bytes(4, "big")
        + aaguid
        + len(cred_id_bytes).to_bytes(2, "big")
        + cred_id_bytes
        + cose_key
    )
    # CBOR map(3): {"fmt": fmt, "attStmt": {}, "authData": auth_data}
    att_obj = (
        b"\xa3"
        + _encode_cbor_tstr("fmt") + _encode_cbor_tstr(fmt)
        + _encode_cbor_tstr("attStmt") + b"\xa0"
        + _encode_cbor_tstr("authData") + _encode_cbor_bstr(auth_data)
    )
    challenge_bytes = hashlib.sha256(pairing_token.encode("utf-8")).digest()
    challenge_b64url = base64.urlsafe_b64encode(challenge_bytes).decode("ascii").rstrip("=")
    client_obj: dict[str, object] = {
        "type": "webauthn.create",
        "challenge": challenge_b64url,
        "origin": origin,
    }
    if cross_origin:
        client_obj["crossOrigin"] = True
    client_data = json.dumps(client_obj).encode("utf-8")
    cred_id_b64url = base64.urlsafe_b64encode(cred_id_bytes).decode("ascii").rstrip("=")
    return {
        "passkey_credential_id": cred_id_b64url,
        "passkey_public_key": spki_b64,
        "passkey_attestation_object": base64.b64encode(att_obj).decode("ascii"),
        "passkey_client_data_json": base64.b64encode(client_data).decode("ascii"),
    }


def _req(url: str, *, method: str = "GET", body: dict | bytes | None = None, headers: dict[str, str] | None = None):
    hdrs = dict(headers or {})
    data: bytes | None = None
    if isinstance(body, dict):
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif isinstance(body, bytes):
        data = body
    if method == "POST":
        sp = urlsplit(url)
        hdrs.setdefault("Origin", f"{sp.scheme}://{sp.netloc}")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()


def _signed_post(base: str, path: str, payload: dict, *, token: str, priv_key):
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


def test_high1_canonicalizes_keys_and_blocks_alternate_encoding_distinctness_bypass(tmp_path: Path):
    now = datetime(2026, 12, 5, 17, 0, tzinfo=UTC)
    store = RemoteDeviceStore(tmp_path / "devices.json")
    _priv, spki_std = generate_p256_keypair()
    der = base64.b64decode(spki_std)
    spki_unpadded = spki_std.rstrip("=")
    spki_urlsafe = base64.urlsafe_b64encode(der).decode("ascii").rstrip("=")
    cose_b64 = base64.b64encode(_make_cose_p256(spki_std)).decode("ascii")

    # Canonicalization returns identical standard padded base64
    assert validate_p256_spki_b64(spki_unpadded) == spki_std
    assert validate_p256_spki_b64(spki_urlsafe) == spki_std

    p = store.create_pairing(host_url="https://faraday.tail.ts.net:8790", now=now)
    for alt in (spki_std, spki_unpadded, spki_urlsafe, cose_b64):
        with pytest.raises(PairingError, match="separate|distinct"):
            store.begin_phone_pairing(
                pairing_token=p["pairing_token"],
                device_name="attacker",
                public_key=spki_std,
                passkey_credential_id="cred-same",
                passkey_public_key=alt,
                now=now,
            )


def test_high2_webauthn_registration_ceremony_enforced_and_credential_id_required_on_unlock(tmp_path: Path):
    store = RemoteDeviceStore(tmp_path / "devices.json")
    bridge = RemoteBridge()
    gw = RemoteGateway(store, bridge, host="127.0.0.1", port=0)
    host, port = gw.start()
    base = f"http://{host}:{port}"
    dev_priv, dev_pub = generate_p256_keypair()
    pk_priv, pk_pub = generate_p256_keypair()
    try:
        p = store.create_pairing(host_url=base)

        # Standalone key without attestationObject/clientDataJSON MUST be refused by /pair/start (400)
        code_no_att, _, _ = _req(
            base + "/pair/start",
            method="POST",
            body={
                "pairing_token": p["pairing_token"],
                "device_name": "phone",
                "public_key": dev_pub,
                "passkey_credential_id": "cred-1",
                "passkey_public_key": pk_pub,
            },
        )
        assert code_no_att == 400

        # Registration with UV bit clear (0x41 instead of 0x45) MUST be refused
        bad_reg = make_webauthn_registration(pk_pub, rp_id=host, origin=base, pairing_token=p["pairing_token"], flags=0x41)
        ok_bad, *_ = verify_webauthn_registration(
            attestation_object_b64=bad_reg["passkey_attestation_object"],
            client_data_json_b64=bad_reg["passkey_client_data_json"],
            expected_origin=base,
            expected_rp_id=host,
            expected_challenge_bytes=hashlib.sha256(p["pairing_token"].encode("utf-8")).digest(),
        )
        assert ok_bad is False

        # Valid registration succeeds via /pair/start
        good_reg = make_webauthn_registration(pk_pub, rp_id=host, origin=base, pairing_token=p["pairing_token"])
        code_ok, hdrs_ok, raw_ok = _req(
            base + "/pair/start",
            method="POST",
            body={
                "pairing_token": p["pairing_token"],
                "device_name": "phone",
                "public_key": dev_pub,
                **good_reg,
            },
        )
        assert code_ok == 200
        # INFO-9 header hardening checks
        assert "python" not in hdrs_ok.get("server", "").lower()
        assert "form-action 'self'" in hdrs_ok.get("content-security-policy", "")
        assert "permissions-policy" in hdrs_ok

        started = json.loads(raw_ok)
        confirmed = store.confirm_pairing(started["attempt_id"], started["confirm_digits"])
        token = confirmed["device_token"]
        did = confirmed["device_id"]

        # Unlock assertion WITHOUT credential_id MUST fail closed!
        ch = store.issue_unlock_challenge(did)
        auth_data = hashlib.sha256(host.encode("utf-8")).digest() + bytes([0x05]) + (1).to_bytes(4, "big")
        client_data = json.dumps({"type": "webauthn.get", "challenge": ch["nonce"], "origin": base}).encode("utf-8")
        sig_b64 = sign_p256(pk_priv, auth_data + hashlib.sha256(client_data).digest())
        missing_cid = {
            "authenticator_data": base64.b64encode(auth_data).decode("ascii"),
            "client_data_json": base64.b64encode(client_data).decode("ascii"),
            "signature": sig_b64,
        }
        assert store.record_unlock(did, challenge_id=ch["challenge_id"], assertion=missing_cid, expected_origin=base) is False

        # MEDIUM-2: Signed POST /logout revokes device server-side immediately!
        code_lo, _, _ = _signed_post(base, "/logout", {"counter": 1, "nonce": "lo-1"}, token=token, priv_key=dev_priv)
        assert code_lo == 200
        assert store.verify_device_token(token) is None
    finally:
        gw.close()


def test_medium1_standing_grant_blocks_all_forbidden_aliases(tmp_path: Path):
    store = StandingGrantStore(tmp_path / "grants.json")
    for alias in (
        "buy", "checkout", "order", "subscribe", "payment", "purchase",
        "trade", "live_trade", "live_trading", "broker_order", "securities_trade",
        "wire", "transfer", "bank_transfer", "send_money", "money_transfer",
        "signup", "register", "create_account", "delete", "remove", "destroy",
        "other_account", "unknown_risky_action",
    ):
        assert can_offer_dont_ask_again(alias, ["alice@example.com"]) is False, f"{alias} must be blocked"
        with pytest.raises(ValueError):
            store.grant(alias, "alice@example.com")

    # Explicit safe outward kinds still allowed when recipients present
    for safe in ("send", "post", "sign"):
        assert can_offer_dont_ask_again(safe, ["alice@example.com"]) is True


def test_medium3_service_worker_cleans_old_caches_and_uses_network_first():
    sw = Path("web/workbench/remote/sw.js").read_text(encoding="utf-8")
    assert "caches.delete" in sw
    assert "faraday-remote-v2" in sw
    # Network-first: fetch(event.request) attempted before caches.match fallback
    fetch_idx = sw.index("fetch(event.request)")
    match_idx = sw.index("caches.match(event.request)")
    assert fetch_idx < match_idx


def test_medium2_remote_js_calls_server_logout_on_signout():
    js = Path("web/workbench/remote/remote.js").read_text(encoding="utf-8")
    assert '"/logout"' in js or "'/logout'" in js
    assert "passkey_attestation_object" in js
    assert "passkey_client_data_json" in js


def test_pass2_cbor_unhashable_key_returns_false_cleanly():
    # Crafted COSE map with an array key ({[]: 1}) must return (False, ...) instead of raising TypeError
    rp = "127.0.0.1"
    origin = "http://127.0.0.1:8790"
    token = "tok-cbor-fuzz"
    cred = b"cred-fuzz"
    crafted_cose = b"\xa1\x80\x01"  # map(1): { []: 1 }
    auth_data = (
        hashlib.sha256(rp.encode()).digest()
        + bytes([0x45])
        + (0).to_bytes(4, "big")
        + bytes(16)
        + len(cred).to_bytes(2, "big")
        + cred
        + crafted_cose
    )
    att_obj = (
        b"\xa3"
        + _encode_cbor_tstr("fmt") + _encode_cbor_tstr("none")
        + _encode_cbor_tstr("attStmt") + b"\xa0"
        + _encode_cbor_tstr("authData") + _encode_cbor_bstr(auth_data)
    )
    ch_bytes = hashlib.sha256(token.encode()).digest()
    client = json.dumps({
        "type": "webauthn.create",
        "challenge": base64.urlsafe_b64encode(ch_bytes).decode().rstrip("="),
        "origin": origin,
    }).encode()
    ok, *_ = verify_webauthn_registration(
        attestation_object_b64=base64.b64encode(att_obj).decode(),
        client_data_json_b64=base64.b64encode(client).decode(),
        expected_origin=origin,
        expected_rp_id=rp,
        expected_challenge_bytes=ch_bytes,
    )
    assert ok is False

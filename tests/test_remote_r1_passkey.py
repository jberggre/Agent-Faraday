"""R1 (security): mandatory platform passkey enrollment and WebAuthn UP+UV unlock."""
from __future__ import annotations

import base64
import hashlib
import json
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from faraday_ops.remote.crypto import generate_p256_keypair, sign_p256
from faraday_ops.remote.gateway import RemoteBridge, RemoteGateway
from faraday_ops.remote.store import PairingError, RemoteDeviceStore


def _make_assertion(
    passkey_priv,
    *,
    rp_id: str,
    nonce: str,
    origin: str,
    credential_id: str = "cred-owner-1",
    flags: int = 0x05,
    sign_count: int = 1,
    cross_origin: bool = False,
) -> dict[str, str]:
    auth_data = (
        hashlib.sha256(rp_id.encode("utf-8")).digest()
        + bytes([flags])
        + int(sign_count).to_bytes(4, "big")
    )
    challenge_b64url = base64.urlsafe_b64encode(nonce.encode("utf-8")).decode("ascii").rstrip("=")
    client_obj: dict[str, object] = {
        "type": "webauthn.get",
        "challenge": challenge_b64url,
        "origin": origin,
    }
    if cross_origin:
        client_obj["crossOrigin"] = True
    client_data = json.dumps(client_obj).encode("utf-8")
    sig_b64 = sign_p256(passkey_priv, auth_data + hashlib.sha256(client_data).digest())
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
) -> tuple[int, dict[str, str], bytes]:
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


def test_pairing_requires_distinct_passkey_and_stores_it_separately(tmp_path: Path):
    now = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)
    store = RemoteDeviceStore(tmp_path / "remote_devices.json")
    dev_priv, dev_pub = generate_p256_keypair()
    pk_priv, pk_pub = generate_p256_keypair()
    _ = (dev_priv, pk_priv)

    p = store.create_pairing(host_url="https://faraday.tail1234.ts.net:8790", now=now)

    # Missing passkey MUST fail closed (no fallback)
    with pytest.raises(PairingError, match="passkey|Passkey"):
        store.begin_phone_pairing(
            pairing_token=p["pairing_token"],
            device_name="pixel-9",
            public_key=dev_pub,
            now=now + timedelta(seconds=1),
        )

    # Reusing device key as passkey MUST be refused
    with pytest.raises(PairingError, match="separate|distinct|passkey|Passkey"):
        store.begin_phone_pairing(
            pairing_token=p["pairing_token"],
            device_name="pixel-9",
            public_key=dev_pub,
            passkey_credential_id="cred-1",
            passkey_public_key=dev_pub,
            now=now + timedelta(seconds=2),
        )

    # Distinct passkey succeeds and is stored separately from public_key
    att = store.begin_phone_pairing(
        pairing_token=p["pairing_token"],
        device_name="pixel-9",
        public_key=dev_pub,
        passkey_credential_id="cred-owner-abc",
        passkey_public_key=pk_pub,
        now=now + timedelta(seconds=3),
    )
    issued = store.confirm_pairing(att["attempt_id"], att["confirm_digits"], now=now + timedelta(seconds=4))
    did = issued["device_id"]

    devices = {d["device_id"]: d for d in store.list_devices()}
    assert devices[did]["public_key"] == dev_pub
    assert devices[did]["passkey_public_key"] == pk_pub
    assert devices[did]["passkey_credential_id"] == "cred-owner-abc"
    assert devices[did]["passkey_rp_id"] == "faraday.tail1234.ts.net"

    # Unlock challenge returns credential_id and rp_id
    ch = store.issue_unlock_challenge(did, now=now + timedelta(hours=13))
    assert ch["credential_id"] == "cred-owner-abc"
    assert ch["rp_id"] == "faraday.tail1234.ts.net"


def test_store_refuses_plain_sig_no_uv_wrong_key_rp_origin_and_backwards_sign_count(tmp_path: Path):
    now = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)
    origin = "https://faraday.tail1234.ts.net:8790"
    rp_id = "faraday.tail1234.ts.net"
    store = RemoteDeviceStore(tmp_path / "remote_devices.json")
    dev_priv, dev_pub = generate_p256_keypair()
    pk_priv, pk_pub = generate_p256_keypair()

    p = store.create_pairing(host_url=origin, now=now)
    att = store.begin_phone_pairing(
        pairing_token=p["pairing_token"],
        device_name="owner-phone",
        public_key=dev_pub,
        passkey_credential_id="cred-owner-1",
        passkey_public_key=pk_pub,
        now=now,
    )
    issued = store.confirm_pairing(att["attempt_id"], att["confirm_digits"], now=now)
    did = issued["device_id"]

    # 1. Plain device-key ECDSA signature is REFUSED
    ch1 = store.issue_unlock_challenge(did, now=now + timedelta(hours=13))
    plain_sig = sign_p256(dev_priv, f"unlock:{did}:{ch1['challenge_id']}:{ch1['nonce']}".encode())
    assert store.record_unlock(
        did, challenge_id=ch1["challenge_id"], assertion=plain_sig, expected_origin=origin, now=now + timedelta(hours=13, seconds=1)
    ) is False

    # 2. WebAuthn assertion signed by device key (not passkey) is REFUSED
    dev_signed_wa = _make_assertion(dev_priv, rp_id=rp_id, nonce=ch1["nonce"], origin=origin, sign_count=1)
    assert store.record_unlock(
        did, challenge_id=ch1["challenge_id"], assertion=dev_signed_wa, expected_origin=origin, now=now + timedelta(hours=13, seconds=2)
    ) is False

    # 3. WebAuthn assertion with UV flag clear (0x01) is REFUSED
    no_uv = _make_assertion(pk_priv, rp_id=rp_id, nonce=ch1["nonce"], origin=origin, flags=0x01, sign_count=1)
    assert store.record_unlock(
        did, challenge_id=ch1["challenge_id"], assertion=no_uv, expected_origin=origin, now=now + timedelta(hours=13, seconds=3)
    ) is False

    # 4. WebAuthn assertion with UP flag clear (0x04) is REFUSED
    no_up = _make_assertion(pk_priv, rp_id=rp_id, nonce=ch1["nonce"], origin=origin, flags=0x04, sign_count=1)
    assert store.record_unlock(
        did, challenge_id=ch1["challenge_id"], assertion=no_up, expected_origin=origin, now=now + timedelta(hours=13, seconds=4)
    ) is False

    # 5. Wrong rpIdHash is REFUSED
    wrong_rp = _make_assertion(pk_priv, rp_id="evil.tail1234.ts.net", nonce=ch1["nonce"], origin=origin, sign_count=1)
    assert store.record_unlock(
        did, challenge_id=ch1["challenge_id"], assertion=wrong_rp, expected_origin=origin, now=now + timedelta(hours=13, seconds=5)
    ) is False

    # 6. Wrong origin or crossOrigin=true is REFUSED
    wrong_orig = _make_assertion(pk_priv, rp_id=rp_id, nonce=ch1["nonce"], origin="https://evil.example.com", sign_count=1)
    assert store.record_unlock(
        did, challenge_id=ch1["challenge_id"], assertion=wrong_orig, expected_origin=origin, now=now + timedelta(hours=13, seconds=6)
    ) is False
    cross_orig = _make_assertion(pk_priv, rp_id=rp_id, nonce=ch1["nonce"], origin=origin, sign_count=1, cross_origin=True)
    assert store.record_unlock(
        did, challenge_id=ch1["challenge_id"], assertion=cross_orig, expected_origin=origin, now=now + timedelta(hours=13, seconds=7)
    ) is False

    # 7. Valid UP+UV assertion with sign_count=2 PASSES
    good_2 = _make_assertion(pk_priv, rp_id=rp_id, nonce=ch1["nonce"], origin=origin, sign_count=2)
    assert store.record_unlock(
        did, challenge_id=ch1["challenge_id"], assertion=good_2, expected_origin=origin, now=now + timedelta(hours=13, seconds=8)
    ) is True

    # 8. Sign count going backwards (1 < 2) or equal (2 == 2) is REFUSED
    ch2 = store.issue_unlock_challenge(did, now=now + timedelta(hours=13, seconds=10))
    backwards = _make_assertion(pk_priv, rp_id=rp_id, nonce=ch2["nonce"], origin=origin, sign_count=1)
    assert store.record_unlock(
        did, challenge_id=ch2["challenge_id"], assertion=backwards, expected_origin=origin, now=now + timedelta(hours=13, seconds=11)
    ) is False
    same_cnt = _make_assertion(pk_priv, rp_id=rp_id, nonce=ch2["nonce"], origin=origin, sign_count=2)
    assert store.record_unlock(
        did, challenge_id=ch2["challenge_id"], assertion=same_cnt, expected_origin=origin, now=now + timedelta(hours=13, seconds=12)
    ) is False

    # 9. Higher sign count (3 > 2) PASSES
    good_3 = _make_assertion(pk_priv, rp_id=rp_id, nonce=ch2["nonce"], origin=origin, sign_count=3)
    assert store.record_unlock(
        did, challenge_id=ch2["challenge_id"], assertion=good_3, expected_origin=origin, now=now + timedelta(hours=13, seconds=13)
    ) is True


def test_gateway_unlock_and_approve_refuse_plain_sig_and_no_uv_and_accept_valid_passkey(tmp_path: Path):
    store = RemoteDeviceStore(tmp_path / "devices.json")
    bridge = RemoteBridge(
        sessions=[{"id": "s1", "title": "Main", "status": "idle", "messages": []}],
        approvals=[{"card_id": "card-r1", "kind": "send", "title": "Send email", "content": "Hello"}],
    )
    gw = RemoteGateway(store, bridge, host="127.0.0.1", port=0)
    host, port = gw.start()
    base = f"http://{host}:{port}"
    dev_priv, dev_pub = generate_p256_keypair()
    pk_priv, pk_pub = generate_p256_keypair()
    try:
        p = store.create_pairing(host_url=base)

        # /pair/start without passkey -> 400
        code_no_pk, _, _ = _req(
            base + "/pair/start",
            method="POST",
            body={"pairing_token": p["pairing_token"], "device_name": "phone", "public_key": dev_pub},
        )
        assert code_no_pk == 400

        # /pair/start with real WebAuthn registration proof -> 200
        from tests.test_remote_security_fixes import make_webauthn_registration

        reg = make_webauthn_registration(
            pk_pub, rp_id=host, origin=base, pairing_token=p["pairing_token"], cred_id_bytes=b"cred-gw-1"
        )
        cred_id = reg["passkey_credential_id"]
        code_ok, _, raw_ok = _req(
            base + "/pair/start",
            method="POST",
            body={
                "pairing_token": p["pairing_token"],
                "device_name": "phone",
                "public_key": dev_pub,
                **reg,
            },
        )
        assert code_ok == 200
        started = json.loads(raw_ok)
        confirmed = store.confirm_pairing(started["attempt_id"], started["confirm_digits"])
        token = confirmed["device_token"]
        did = confirmed["device_id"]
        auth = {"Authorization": f"Bearer {token}"}

        # Request challenge -> contains credential_id & rp_id
        code_ch, _, raw_ch = _req(base + "/unlock", method="POST", body={"request_challenge": True}, headers=auth)
        assert code_ch == 200
        ch = json.loads(raw_ch)["challenge"]
        assert ch["credential_id"] == cred_id
        assert ch["rp_id"] == host

        # /unlock with plain device-key signature -> 403 REFUSED
        plain_sig = sign_p256(dev_priv, f"unlock:{did}:{ch['challenge_id']}:{ch['nonce']}".encode())
        code_u_plain, _, _ = _req(
            base + "/unlock",
            method="POST",
            body={"challenge_id": ch["challenge_id"], "assertion": plain_sig},
            headers=auth,
        )
        assert code_u_plain == 403

        # /unlock with UV flag clear -> 403 REFUSED
        no_uv = _make_assertion(pk_priv, rp_id=host, nonce=ch["nonce"], origin=base, credential_id=cred_id, flags=0x01, sign_count=1)
        code_u_nouv, _, _ = _req(
            base + "/unlock",
            method="POST",
            body={"challenge_id": ch["challenge_id"], "assertion": no_uv},
            headers=auth,
        )
        assert code_u_nouv == 403

        # /unlock with valid UP+UV assertion -> 200
        good_u = _make_assertion(pk_priv, rp_id=host, nonce=ch["nonce"], origin=base, credential_id=cred_id, flags=0x05, sign_count=1)
        code_u_ok, _, _ = _req(
            base + "/unlock",
            method="POST",
            body={"challenge_id": ch["challenge_id"], "assertion": good_u},
            headers=auth,
        )
        assert code_u_ok == 200

        # /approve with plain device-key signature -> 403 REFUSED
        code_ch2, _, raw_ch2 = _req(base + "/unlock", method="POST", body={"request_challenge": True}, headers=auth)
        ch2 = json.loads(raw_ch2)["challenge"]
        plain_ap = sign_p256(dev_priv, f"unlock:{did}:{ch2['challenge_id']}:{ch2['nonce']}".encode())
        code_ap_plain, _, raw_ap_plain = _signed_post(
            base,
            "/approve",
            {
                "card_id": "card-r1",
                "counter": 1,
                "nonce": "n-1",
                "unlock_challenge_id": ch2["challenge_id"],
                "unlock_assertion": plain_ap,
            },
            token=token,
            priv_key=dev_priv,
        )
        assert code_ap_plain == 403
        ch3 = json.loads(raw_ap_plain)["challenge"]
        assert ch3["credential_id"] == cred_id

        # /approve with UV flag clear -> 403 REFUSED
        no_uv_ap = _make_assertion(pk_priv, rp_id=host, nonce=ch3["nonce"], origin=base, credential_id=cred_id, flags=0x01, sign_count=2)
        code_ap_nouv, _, raw_ap_nouv = _signed_post(
            base,
            "/approve",
            {
                "card_id": "card-r1",
                "counter": 2,
                "nonce": "n-2",
                "unlock_challenge_id": ch3["challenge_id"],
                "unlock_assertion": no_uv_ap,
            },
            token=token,
            priv_key=dev_priv,
        )
        assert code_ap_nouv == 403
        ch4 = json.loads(raw_ap_nouv)["challenge"]

        # /approve with valid UP+UV passkey assertion -> 200
        good_ap = _make_assertion(pk_priv, rp_id=host, nonce=ch4["nonce"], origin=base, credential_id=cred_id, flags=0x05, sign_count=2)
        code_ap_ok, _, raw_ap_ok = _signed_post(
            base,
            "/approve",
            {
                "card_id": "card-r1",
                "counter": 3,
                "nonce": "n-3",
                "unlock_challenge_id": ch4["challenge_id"],
                "unlock_assertion": good_ap,
            },
            token=token,
            priv_key=dev_priv,
        )
        assert code_ap_ok == 200
        assert json.loads(raw_ap_ok)["decision"] == "approve"
    finally:
        gw.close()


def test_legacy_device_without_passkey_fails_closed_and_cose_passkey_is_supported(tmp_path: Path):
    now = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)
    origin = "https://faraday.tail1234.ts.net:8790"
    rp_id = "faraday.tail1234.ts.net"
    store = RemoteDeviceStore(tmp_path / "remote_devices.json")
    dev_priv, dev_pub = generate_p256_keypair()
    pk_priv, pk_pub = generate_p256_keypair()

    # Build a valid RFC 8152 COSE EC2 P-256 CBOR key from pk_pub's raw X, Y coordinates
    der = base64.b64decode(pk_pub)
    x_bytes, y_bytes = der[-64:-32], der[-32:]
    # CBOR map(5): {1: 2, 3: -7, -1: 1, -2: bstr(32), -3: bstr(32)}
    cose_raw = (
        b"\xa5"
        b"\x01\x02"
        b"\x03\x26"
        b"\x20\x01"
        b"\x21\x58\x20" + x_bytes
        + b"\x22\x58\x20" + y_bytes
    )
    cose_b64 = base64.b64encode(cose_raw).decode("ascii")

    p = store.create_pairing(host_url=origin, now=now)
    att = store.begin_phone_pairing(
        pairing_token=p["pairing_token"],
        device_name="cose-phone",
        public_key=dev_pub,
        passkey_credential_id="cred-cose-1",
        passkey_public_key=cose_b64,
        now=now,
    )
    issued = store.confirm_pairing(att["attempt_id"], att["confirm_digits"], now=now)
    did = issued["device_id"]

    ch = store.issue_unlock_challenge(did, now=now + timedelta(hours=13))
    good = _make_assertion(pk_priv, rp_id=rp_id, nonce=ch["nonce"], origin=origin, credential_id="cred-cose-1", flags=0x05, sign_count=1)
    assert store.record_unlock(did, challenge_id=ch["challenge_id"], assertion=good, expected_origin=origin, now=now + timedelta(hours=13, seconds=1)) is True

    # Simulate a legacy device record missing passkey_public_key -> MUST fail closed, never fall back to device key!
    raw = json.loads((tmp_path / "remote_devices.json").read_text(encoding="utf-8"))
    raw["devices"][did]["passkey_public_key"] = ""
    (tmp_path / "remote_devices.json").write_text(json.dumps(raw), encoding="utf-8")

    ch2 = store.issue_unlock_challenge(did, now=now + timedelta(hours=14))
    dev_wa = _make_assertion(dev_priv, rp_id=rp_id, nonce=ch2["nonce"], origin=origin, credential_id="cred-cose-1", flags=0x05, sign_count=2)
    assert store.record_unlock(did, challenge_id=ch2["challenge_id"], assertion=dev_wa, expected_origin=origin, now=now + timedelta(hours=14, seconds=1)) is False


def test_remote_js_enrolls_passkey_and_has_no_plain_unlock_fallback():
    js = Path("web/workbench/remote/remote.js").read_text(encoding="utf-8")
    assert "navigator.credentials.create" in js
    assert 'authenticatorAttachment: "platform"' in js or "authenticatorAttachment: 'platform'" in js
    assert 'userVerification: "required"' in js or "userVerification: 'required'" in js
    assert "allowCredentials" in js
    assert "function b64UrlToBytes(" in js
    assert "function bytesToB64Url(" in js
    assert 'crypto.subtle.digest("SHA-256"' in js
    assert "passkey_attestation_object" in js
    assert "signText(`unlock:" not in js
    assert 'signText("unlock:' not in js

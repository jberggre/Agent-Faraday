"""RC1: Tailscale-only network guard, cryptographic pairing/device store, WebAuthn/ECDSA unlock, replay & rate limits."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from faraday_ops.remote.crypto import (
    generate_p256_keypair,
    sign_p256,
    validate_p256_spki_b64,
)
from faraday_ops.remote.net import (
    detect_tailscale_info,
    is_tailscale_address,
    validate_bind_address,
)
from faraday_ops.remote.store import (
    PairingError,
    RateLimiter,
    RemoteDeviceStore,
    render_qr_svg,
)
from faraday_ops.workbench.settings import FIELDS

from tests.conftest import repo_config_file


def _make_webauthn_assertion(priv, *, nonce: str, origin: str, credential_id: str = "", flags: int = 0x05, sign_count: int = 1) -> dict[str, str]:
    rp_id_hash = hashlib.sha256(b"faraday.tail.ts.net").digest()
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


def _make_passkey_credential() -> tuple[Any, str, str]:
    """Generate a distinct P-256 passkey keypair and return (private_key, credential_id_b64, public_key_spki_b64)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    priv = ec.generate_private_key(ec.SECP256R1())
    spki = priv.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    cred_id = secrets.token_bytes(32)
    return priv, base64.b64encode(cred_id).decode("ascii"), base64.b64encode(spki).decode("ascii")


def test_tailscale_address_validation_rejects_wildcard_lan_public_and_zone_ids():
    assert is_tailscale_address("100.64.0.1") is True
    assert is_tailscale_address("100.127.255.254") is True
    assert is_tailscale_address("fd7a:115c:a1e0::1234") is True

    for bad in (
        "0.0.0.0",
        "::",
        "192.168.1.20",
        "10.0.0.5",
        "172.16.0.1",
        "8.8.8.8",
        "100.128.0.1",
        "::ffff:192.168.1.1",
        "fd7a:115c:a1e0::1%eth0",
        "not-an-ip",
    ):
        assert is_tailscale_address(bad) is False
        with pytest.raises(ValueError, match="Tailscale|loopback|refused"):
            validate_bind_address(bad)

    assert validate_bind_address("100.88.1.9") == "100.88.1.9"
    assert validate_bind_address("127.0.0.1", allow_loopback=True) == "127.0.0.1"
    with pytest.raises(ValueError):
        validate_bind_address("127.0.0.1", allow_loopback=False)


def test_detect_tailscale_info_parses_status_json():
    fake_json = '{"Self": {"TailscaleIPs": ["100.90.10.2", "fd7a:115c:a1e0::2"], "DNSName": "faraday-host.tail1234.ts.net."}}'
    info = detect_tailscale_info(runner=lambda cmd: (0, fake_json, ""))
    assert info["available"] is True
    assert info["ip"] == "100.90.10.2"
    assert info["magicdns"] == "faraday-host.tail1234.ts.net"

    missing = detect_tailscale_info(runner=lambda cmd: (1, "", "not running"))
    assert missing["available"] is False
    assert missing["ip"] == ""


def test_pairing_requires_valid_p256_spki_key_and_hashes_tokens_at_rest(tmp_path: Path):
    now = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)
    store = RemoteDeviceStore(tmp_path / "remote_devices.json")
    _priv, pub_b64 = generate_p256_keypair()
    assert validate_p256_spki_b64(pub_b64) == pub_b64

    # Generate a distinct passkey for pairing tests
    _pk_priv, _pk_pub = generate_p256_keypair()
    _cred_id = secrets.token_hex(16)
    _pk2 = (_cred_id, _pk_priv, _pk_pub)

    # Start pairing -> 32-byte token, fragment URL (#t=), local SVG QR, mode 0600, no plaintext token on disk
    p1 = store.create_pairing(host_url="https://faraday-host.tail1234.ts.net:8790", now=now)
    assert "#t=" in p1["qr_url"]
    assert "?t=" not in p1["qr_url"]
    assert "<svg" in p1["qr_svg"] and "</svg>" in p1["qr_svg"]
    raw_file = (tmp_path / "remote_devices.json").read_text(encoding="utf-8")
    assert p1["pairing_token"] not in raw_file
    assert stat.S_IMODE(os.stat(tmp_path / "remote_devices.json").st_mode) == 0o600

    # Reject empty / fallback / malformed public keys
    for bad_pk in ("", "fallback-abc", "not-a-p256-key"):
        with pytest.raises(PairingError, match="public key"):
            store.begin_phone_pairing(
                pairing_token=p1["pairing_token"],
                device_name="pixel-9",
                public_key=bad_pk,
                now=now + timedelta(seconds=5),
            )

    # Reject missing passkey credential_id
    with pytest.raises(PairingError, match="Passkey enrollment is required"):
        store.begin_phone_pairing(
            pairing_token=p1["pairing_token"],
            device_name="pixel-9",
            public_key=pub_b64,
            passkey_credential_id="",
            passkey_public_key=_pk2[2],
            now=now + timedelta(seconds=8),
        )

    # Reject missing passkey public key
    with pytest.raises(PairingError, match="Passkey enrollment is required"):
        store.begin_phone_pairing(
            pairing_token=p1["pairing_token"],
            device_name="pixel-9",
            public_key=pub_b64,
            passkey_credential_id=_pk2[0],
            passkey_public_key="",
            now=now + timedelta(seconds=9),
        )

    # Reject passkey public key that matches device public key
    with pytest.raises(PairingError, match="Passkey public key must be separate"):
        store.begin_phone_pairing(
            pairing_token=p1["pairing_token"],
            device_name="pixel-9",
            public_key=pub_b64,
            passkey_credential_id=_pk2[0],
            passkey_public_key=pub_b64,
            now=now + timedelta(seconds=10),
        )

    # Reject invalid passkey public key (not valid P-256 SPKI)
    with pytest.raises(PairingError, match="Passkey enrollment is required"):
        store.begin_phone_pairing(
            pairing_token=p1["pairing_token"],
            device_name="pixel-9",
            public_key=pub_b64,
            passkey_credential_id=_pk2[0],
            passkey_public_key="not-a-key",
            now=now + timedelta(seconds=11),
        )

    # Valid pairing attempt with distinct passkey succeeds
    p3 = store.create_pairing(host_url="https://faraday-host.tail1234.ts.net:8790", now=now)
    attempt = store.begin_phone_pairing(
        pairing_token=p3["pairing_token"],
        device_name="pixel-9",
        public_key=pub_b64,
        passkey_credential_id=_pk2[0],
        passkey_public_key=_pk2[2],
        client_ip="100.90.10.5",
        now=now + timedelta(seconds=20),
    )
    assert len(attempt["confirm_digits"]) == 6 and attempt["confirm_digits"].isdigit()

    wrong = "000000" if attempt["confirm_digits"] != "000000" else "999999"
    for _ in range(3):
        with pytest.raises(PairingError):
            store.confirm_pairing(attempt["attempt_id"], wrong, now=now + timedelta(seconds=25))
    with pytest.raises(PairingError, match="burned|invalid|expired"):
        store.confirm_pairing(attempt["attempt_id"], attempt["confirm_digits"], now=now + timedelta(seconds=30))

    # Fresh pairing + right digits issues a 256-bit device token stored hashed only
    p4 = store.create_pairing(host_url="https://faraday-host.tail1234.ts.net:8790", now=now)
    pk_priv4, pk_pub4 = generate_p256_keypair()
    cred_id4 = secrets.token_hex(16)
    att4 = store.begin_phone_pairing(
        pairing_token=p4["pairing_token"],
        device_name="iphone-owner",
        public_key=pub_b64,
        passkey_credential_id=cred_id4,
        passkey_public_key=pk_pub4,
        client_ip="100.90.10.6",
        now=now + timedelta(seconds=35),
    )
    issued = store.confirm_pairing(att4["attempt_id"], att4["confirm_digits"], now=now + timedelta(seconds=40))
    assert issued["device_id"] and len(issued["device_token"]) >= 32
    assert issued["device_token"] not in (tmp_path / "remote_devices.json").read_text(encoding="utf-8")


def test_device_token_lifetimes_cryptographic_unlock_webauthn_uv_and_push_cleanup(tmp_path: Path):
    now = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)
    store = RemoteDeviceStore(tmp_path / "remote_devices.json")
    priv, pub_b64 = generate_p256_keypair()
    other_priv, _other_pub = generate_p256_keypair()

    # Generate a distinct passkey for this device
    pk_priv, pk_pub = generate_p256_keypair()
    cred_id = secrets.token_hex(16)

    p = store.create_pairing(host_url="https://faraday.tail.ts.net:8790", now=now)
    att = store.begin_phone_pairing(
        pairing_token=p["pairing_token"],
        device_name="my-phone",
        public_key=pub_b64,
        passkey_credential_id=cred_id,
        passkey_public_key=pk_pub,
        client_ip="100.64.1.2",
        now=now,
    )
    issued = store.confirm_pairing(att["attempt_id"], att["confirm_digits"], now=now)
    token = issued["device_token"]
    did = issued["device_id"]

    # Valid within 30d, extends sliding window, idle >30d expires, 90d absolute cap enforced
    dev = store.verify_device_token(token, now=now + timedelta(days=20), client_ip="100.64.1.3")
    assert dev is not None and dev["last_address"] == "100.64.1.3"
    assert store.verify_device_token(token, now=now + timedelta(days=45)) is not None
    assert store.verify_device_token(token, now=now + timedelta(days=80)) is None

    # Cryptographic unlock: dummy string MUST fail; wrong key MUST fail; WebAuthn without UV MUST fail
    assert store.unlock_valid(did, now=now + timedelta(hours=1)) is True
    assert store.unlock_valid(did, now=now + timedelta(hours=13)) is False
    ch = store.issue_unlock_challenge(did, now=now + timedelta(hours=13))
    assert store.record_unlock(did, challenge_id=ch["challenge_id"], assertion="dummy-string", now=now + timedelta(hours=13, seconds=2)) is False

    # Wrong key signature fails (plain string rejected)
    bad_sig = sign_p256(other_priv, f"unlock:{did}:{ch['challenge_id']}:{ch['nonce']}".encode())
    assert store.record_unlock(did, challenge_id=ch["challenge_id"], assertion=bad_sig, now=now + timedelta(hours=13, seconds=3)) is False

    # WebAuthn with UP only (flags=0x01, missing UV bit 0x04) fails!
    no_uv = _make_webauthn_assertion(pk_priv, nonce=ch["nonce"], origin="https://faraday.tail.ts.net:8790", credential_id=cred_id, flags=0x01)
    assert store.record_unlock(did, challenge_id=ch["challenge_id"], assertion=no_uv, expected_origin="https://faraday.tail.ts.net:8790", now=now + timedelta(hours=13, seconds=4)) is False

    # WebAuthn with UP+UV (flags=0x05) succeeds!
    with_uv = _make_webauthn_assertion(pk_priv, nonce=ch["nonce"], origin="https://faraday.tail.ts.net:8790", credential_id=cred_id, flags=0x05)
    assert store.record_unlock(did, challenge_id=ch["challenge_id"], assertion=with_uv, expected_origin="https://faraday.tail.ts.net:8790", now=now + timedelta(hours=13, seconds=5)) is True
    assert store.unlock_valid(did, now=now + timedelta(hours=13, seconds=10)) is True

    # Sign count: second unlock with same sign_count must fail (replay)
    ch2 = store.issue_unlock_challenge(did, now=now + timedelta(hours=14))
    replay_assertion = _make_webauthn_assertion(pk_priv, nonce=ch2["nonce"], origin="https://faraday.tail.ts.net:8790", credential_id=cred_id, flags=0x05)
    assert store.record_unlock(did, challenge_id=ch2["challenge_id"], assertion=replay_assertion, expected_origin="https://faraday.tail.ts.net:8790", now=now + timedelta(hours=14, seconds=1)) is False

    # Sign count: incrementing sign_count succeeds
    inc_assertion = _make_webauthn_assertion(pk_priv, nonce=ch2["nonce"], origin="https://faraday.tail.ts.net:8790", credential_id=cred_id, flags=0x05, sign_count=2)
    assert store.record_unlock(did, challenge_id=ch2["challenge_id"], assertion=inc_assertion, expected_origin="https://faraday.tail.ts.net:8790", now=now + timedelta(hours=14, seconds=2)) is True

    # Issuing multiple challenges caps disk entries to 1 active challenge per device
    for i in range(5):
        store.issue_unlock_challenge(did, now=now + timedelta(hours=13, seconds=20 + i))
    raw_state = json.loads((tmp_path / "remote_devices.json").read_text(encoding="utf-8"))
    assert len(raw_state["unlocks"]) == 1

    # Push subscription rejects HTTP / private / Tailscale CGNAT / .ts.net / localhost. / shorthand IPv4 SSRF endpoints!
    for bad_ep in (
        "http://push.example.com/1",
        "https://127.0.0.1/hook",
        "https://100.64.0.1/hook",
        "https://host.tail.ts.net/hook",
        "https://localhost./hook",
        "https://127.1/hook",
        "https://2130706433/hook",
        "https://0x7f000001/hook",
        "https://user:pass@example.com/hook",
        "https://push.example.com:8443/hook",
    ):
        with pytest.raises(ValueError):
            store.save_push_subscription(did, {"endpoint": bad_ep, "keys": {"p256dh": "a", "auth": "b"}})

    store.save_push_subscription(did, {"endpoint": "https://push.example.com/sub/1", "keys": {"p256dh": "pk", "auth": "au"}})
    assert len(store.list_push_subscriptions(now=now + timedelta(days=1))) == 1

    assert store.revoke_device(did) is True
    assert store.list_push_subscriptions(now=now + timedelta(days=1)) == []
    assert store.verify_device_token(token, now=now + timedelta(days=1)) is None


def test_replay_protection_and_rate_limiter(tmp_path: Path):
    now = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)
    store = RemoteDeviceStore(tmp_path / "remote_devices.json")
    assert store.check_replay("dev-1", counter=1, nonce="n1", now=now) is True
    assert store.check_replay("dev-1", counter=2, nonce="n1", now=now + timedelta(seconds=5)) is False
    assert store.check_replay("dev-1", counter=1, nonce="n2", now=now + timedelta(seconds=10)) is False
    assert store.check_replay("dev-1", counter=2, nonce="n2", now=now + timedelta(seconds=10)) is True

    limiter = RateLimiter(global_rps=20)
    for _ in range(5):
        assert limiter.allow("pair:100.64.0.1", limit=5, window_s=600, now_s=1000.0) is True
    assert limiter.allow("pair:100.64.0.1", limit=5, window_s=600, now_s=1001.0) is False
    assert limiter.allow("pair:100.64.0.1", limit=5, window_s=600, now_s=1602.0) is True
    # Separate global bucket allows full 20 rps without double counting
    for _ in range(20):
        assert limiter.allow_global(now_s=2000.0) is True
    assert limiter.allow_global(now_s=2000.0) is False


def test_render_qr_svg_and_config_settings_defaults():
    svg = render_qr_svg("https://faraday.tail.ts.net:8790/pair#t=abc123")
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    cfg = yaml.safe_load(repo_config_file().read_text(encoding="utf-8"))
    assert cfg["remote"]["enabled"] is False
    assert int(cfg["remote"]["port"]) == 8790
    assert int(cfg["remote"]["send_limit_per_min"]) == 30
    assert int(cfg["remote"]["approve_limit_per_min"]) == 10
    assert "remote.enabled" in FIELDS
    assert "remote.port" in FIELDS

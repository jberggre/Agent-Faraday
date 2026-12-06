"""R3: Declare cryptography dependency, remove pure-Python ECDSA fallback, and fail closed on ImportError."""
from __future__ import annotations

import base64
import builtins
from pathlib import Path

import pytest

from faraday_ops.remote import crypto
from faraday_ops.remote.crypto import (
    generate_p256_keypair,
    sign_p256,
    validate_p256_spki_b64,
    verify_p256_signature,
)
from faraday_ops.remote.gateway import RemoteBridge, RemoteGateway
from faraday_ops.remote.manager import RemoteError, RemoteManager
from faraday_ops.remote.store import RemoteDeviceStore


def _block_cryptography(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "cryptography" or name.startswith("cryptography."):
            raise ImportError("simulated missing cryptography")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", guarded_import)


def test_cryptography_is_declared_in_requirements_and_pyproject():
    req = Path("requirements.txt").read_text(encoding="utf-8")
    pyp = Path("pyproject.toml").read_text(encoding="utf-8")
    assert any(line.strip().startswith("cryptography==") for line in req.splitlines())
    assert '"cryptography==' in pyp or "'cryptography==" in pyp


def test_pure_python_ecdsa_fallback_is_deleted():
    for forbidden in ("_verify_pure_p256", "_ec_add", "_ec_mul"):
        assert not hasattr(crypto, forbidden), f"{forbidden} must be deleted"
    src = Path("faraday_ops/remote/crypto.py").read_text(encoding="utf-8")
    assert "_verify_pure_p256" not in src
    assert "_ec_add" not in src
    assert "_ec_mul" not in src


def test_missing_cryptography_fails_closed_for_verify_and_gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    priv, pub_b64 = generate_p256_keypair()
    msg = b"remote-control-r3-check"
    sig_b64 = sign_p256(priv, msg)
    assert verify_p256_signature(pub_b64, msg, sig_b64) is True

    _block_cryptography(monkeypatch)

    # Signature check MUST fail closed (return False), never fall back to pure Python
    assert verify_p256_signature(pub_b64, msg, sig_b64) is False

    # Key validation MUST fail closed
    with pytest.raises((ValueError, RuntimeError)):
        validate_p256_spki_b64(pub_b64)

    # Gateway and RemoteManager MUST refuse to open when cryptography is unavailable
    store = RemoteDeviceStore(tmp_path / "devices.json")
    bridge = RemoteBridge()
    with pytest.raises((RuntimeError, ValueError)):
        RemoteGateway(store, bridge, host="127.0.0.1", port=0)

    mgr = RemoteManager(data_dir=tmp_path, cfg={"remote": {"enabled": True, "port": 0}})
    with pytest.raises(RemoteError, match="cryptography"):
        mgr.open_gateway(host="127.0.0.1", port=0, allow_loopback=True)


def test_p256_verify_accepts_der_and_raw_ieee_p1363_and_rejects_bad_sigs():
    from cryptography.hazmat.primitives.asymmetric import utils

    priv, pub_b64 = generate_p256_keypair()
    msg = b"POST:/send:1:abc:deadbeef"
    der_sig_b64 = sign_p256(priv, msg)
    assert verify_p256_signature(pub_b64, msg, der_sig_b64) is True

    # Convert DER sig to raw 64-byte IEEE P1363 (what WebCrypto returns)
    r, s = utils.decode_dss_signature(base64.b64decode(der_sig_b64))
    raw_b64 = base64.b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).decode("ascii")
    assert verify_p256_signature(pub_b64, msg, raw_b64) is True

    # Tampered message fails
    assert verify_p256_signature(pub_b64, msg + b"x", der_sig_b64) is False
    assert verify_p256_signature(pub_b64, msg + b"x", raw_b64) is False

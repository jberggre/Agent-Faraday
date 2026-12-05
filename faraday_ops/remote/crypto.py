"""ECDSA P-256 device-key validation, proof-of-possession, and WebAuthn verification."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

# Standard 26-byte DER SPKI prefix for uncompressed NIST P-256 (secp256r1) public key:
# SEQUENCE { SEQUENCE { OID ecPublicKey, OID prime256v1 }, BIT STRING (65 bytes: 0x04 || X || Y) }
_P256_SPKI_PREFIX = bytes.fromhex(
    "3059301306072a8648ce3d020106082a8648ce3d030107034200"
)

# NIST P-256 curve parameters (FIPS 186-4) for pure-Python fallback verification
_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_A = _P - 3
_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
_GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551


def _b64url_decode(value: str) -> bytes:
    s = value.strip()
    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _b64_decode_any(value: str) -> bytes:
    s = value.strip()
    if not s:
        raise ValueError("empty base64")
    if "-" in s or "_" in s:
        return _b64url_decode(s)
    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.b64decode(s + pad, validate=True)


def _parse_p256_spki_point(public_key_b64: str) -> tuple[int, int]:
    """Decode and strictly validate a base64 SPKI DER uncompressed P-256 public key."""
    if not isinstance(public_key_b64, str) or not public_key_b64.strip():
        raise ValueError("public_key must be a non-empty base64 SPKI ECDSA P-256 key")
    try:
        der = _b64_decode_any(public_key_b64)
    except Exception as exc:
        raise ValueError("public_key is not valid base64") from exc
    if len(der) != len(_P256_SPKI_PREFIX) + 65:
        raise ValueError("public_key must be a 91-byte SPKI DER uncompressed P-256 key")
    if not der.startswith(_P256_SPKI_PREFIX) or der[len(_P256_SPKI_PREFIX)] != 0x04:
        raise ValueError("public_key is not a valid P-256 SPKI uncompressed key")
    raw = der[len(_P256_SPKI_PREFIX) + 1 :]
    x = int.from_bytes(raw[:32], "big")
    y = int.from_bytes(raw[32:], "big")
    if not (0 <= x < _P and 0 <= y < _P):
        raise ValueError("public_key coordinates out of range")
    if (y * y - (x * x * x + _A * x + _B)) % _P != 0:
        raise ValueError("public_key point is not on NIST P-256 curve")
    return x, y


def validate_p256_spki_b64(public_key_b64: str) -> str:
    """Validate and return a base64 SPKI DER P-256 public key, raising ValueError if invalid."""
    _parse_p256_spki_point(public_key_b64)
    return public_key_b64.strip()


def _parse_ecdsa_sig(sig: bytes) -> tuple[int, int] | None:
    """Parse either raw 64-byte IEEE P1363 (r||s) or ASN.1 DER ECDSA P-256 signature."""
    if len(sig) == 64:
        return int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
    # ASN.1 DER: 0x30 <len> 0x02 <rlen> <r> 0x02 <slen> <s>
    if len(sig) < 8 or sig[0] != 0x30:
        return None
    seq_len = sig[1]
    if 2 + seq_len != len(sig) or sig[2] != 0x02:
        return None
    r_len = sig[3]
    r_end = 4 + r_len
    if r_end + 2 > len(sig) or sig[r_end] != 0x02:
        return None
    s_len = sig[r_end + 1]
    s_start = r_end + 2
    if s_start + s_len != len(sig):
        return None
    r = int.from_bytes(sig[4:r_end], "big")
    s = int.from_bytes(sig[s_start:], "big")
    return r, s


def _ec_add(p1: tuple[int, int] | None, p2: tuple[int, int] | None) -> tuple[int, int] | None:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2:
        if (y1 + y2) % _P == 0:
            return None
        lam = (3 * x1 * x1 + _A) * pow(2 * y1, -1, _P) % _P
    else:
        lam = (y2 - y1) * pow(x2 - x1, -1, _P) % _P
    x3 = (lam * lam - x1 - x2) % _P
    y3 = (lam * (x1 - x3) - y1) % _P
    return x3, y3


def _ec_mul(k: int, pt: tuple[int, int]) -> tuple[int, int] | None:
    res: tuple[int, int] | None = None
    addend: tuple[int, int] | None = pt
    while k > 0:
        if k & 1:
            res = _ec_add(res, addend)
        addend = _ec_add(addend, addend)
        k >>= 1
    return res


def _verify_pure_p256(qx: int, qy: int, digest: bytes, r: int, s: int) -> bool:
    if not (1 <= r < _N and 1 <= s < _N):
        return False
    z = int.from_bytes(digest, "big")
    w = pow(s, -1, _N)
    u1 = (z * w) % _N
    u2 = (r * w) % _N
    pt = _ec_add(_ec_mul(u1, (_GX, _GY)), _ec_mul(u2, (qx, qy)))
    if pt is None:
        return False
    return (pt[0] % _N) == r


def verify_p256_signature(public_key_b64: str, message: bytes, signature_b64: str) -> bool:
    """Verify an ECDSA-P256-SHA256 signature (raw 64-byte r||s or DER) against a base64 SPKI public key."""
    try:
        qx, qy = _parse_p256_spki_point(public_key_b64)
        sig_bytes = _b64_decode_any(signature_b64)
    except (ValueError, TypeError):
        return False

    # Fast path with cryptography if available, else pure-Python FIPS 186-4 fallback
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, utils

        der_key = _b64_decode_any(public_key_b64)
        pub = serialization.load_der_public_key(der_key)
        if not isinstance(pub, ec.EllipticCurvePublicKey):
            return False
        parsed = _parse_ecdsa_sig(sig_bytes)
        if parsed is None:
            return False
        der_sig = utils.encode_dss_signature(parsed[0], parsed[1])
        pub.verify(der_sig, message, ec.ECDSA(hashes.SHA256()))
        return True
    except ImportError:
        parsed = _parse_ecdsa_sig(sig_bytes)
        if parsed is None:
            return False
        return _verify_pure_p256(qx, qy, hashlib.sha256(message).digest(), parsed[0], parsed[1])
    except (InvalidSignature, ValueError, TypeError):
        return False


def verify_webauthn_assertion(
    public_key_b64: str,
    *,
    expected_challenge: str,
    expected_origin: str,
    authenticator_data_b64: str,
    client_data_json_b64: str,
    signature_b64: str,
) -> bool:
    """Verify a WebAuthn assertion with UP (0x01), UV (0x04), origin, and rpIdHash checks."""
    if not expected_origin or not expected_origin.strip():
        return False
    try:
        from urllib.parse import urlsplit

        auth_data = _b64_decode_any(authenticator_data_b64)
        client_data_raw = _b64_decode_any(client_data_json_b64)
        client_data: dict[str, Any] = json.loads(client_data_raw.decode("utf-8"))
        expected_rp_host = (urlsplit(expected_origin.strip()).hostname or "").lower()
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
        return False

    if not isinstance(client_data, dict) or len(auth_data) < 37 or not expected_rp_host:
        return False
    # First 32 bytes of authenticatorData must match SHA-256(rpId)
    expected_rp_hash = hashlib.sha256(expected_rp_host.encode("utf-8")).digest()
    if auth_data[:32] != expected_rp_hash:
        return False

    flags = auth_data[32]
    # Bit 0 (0x01): User Present (UP); Bit 2 (0x04): User Verified (UV, biometric/PIN unlock)
    if not (flags & 0x01) or not (flags & 0x04):
        return False

    if client_data.get("type") != "webauthn.get":
        return False

    got_origin = str(client_data.get("origin") or "").rstrip("/").lower()
    if got_origin != expected_origin.strip().rstrip("/").lower():
        return False

    got_challenge = str(client_data.get("challenge") or "")
    expected_b64url = base64.urlsafe_b64encode(expected_challenge.encode("utf-8")).decode("ascii").rstrip("=")
    if got_challenge not in (expected_challenge, expected_b64url):
        return False

    signed_payload = auth_data + hashlib.sha256(client_data_raw).digest()
    return verify_p256_signature(public_key_b64, signed_payload, signature_b64)


def generate_p256_keypair() -> tuple[Any, str]:
    """Generate an ECDSA P-256 keypair (returns `(private_key, spki_b64)`). Used by tests/tools."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    priv = ec.generate_private_key(ec.SECP256R1())
    spki = priv.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv, base64.b64encode(spki).decode("ascii")


def sign_p256(private_key: Any, message: bytes) -> str:
    """Sign *message* with an ECDSA P-256 private key, returning base64 signature."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    sig = private_key.sign(message, ec.ECDSA(hashes.SHA256()))
    return base64.b64encode(sig).decode("ascii")

"""ECDSA P-256 device-key validation, proof-of-possession, and WebAuthn verification."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any


# Standard 26-byte DER SPKI prefix for uncompressed NIST P-256 (secp256r1) public key:
# SEQUENCE { SEQUENCE { OID ecPublicKey, OID prime256v1 }, BIT STRING (65 bytes: 0x04 || X || Y) }
_P256_SPKI_PREFIX = bytes.fromhex(
    "3059301306072a8648ce3d020106082a8648ce3d030107034200"
)


def require_cryptography() -> None:
    """Import the cryptography package; raise RuntimeError if unavailable."""
    try:
        from cryptography.hazmat.primitives.asymmetric import ec  # noqa: F401
        from cryptography.hazmat.primitives import serialization  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("cryptography package is required for Remote Control") from exc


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


def validate_p256_spki_b64(public_key_b64: str) -> str:
    """Validate and return a base64 SPKI DER P-256 public key, raising ValueError if invalid."""
    require_cryptography()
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
    # Verify with cryptography that it is a real SECP256R1 public key
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    pub = serialization.load_der_public_key(der)
    if not isinstance(pub, ec.EllipticCurvePublicKey):
        raise ValueError("public_key is not an EC elliptic curve public key")
    if not isinstance(pub.curve, ec.SECP256R1):
        raise ValueError("public_key is not a P-256 (secp256r1) key")
    # Return canonical standard padded base64 of the 91-byte SPKI DER
    return base64.b64encode(der).decode("ascii")


def _decode_cbor_item(data: bytes, offset: int, _depth: int = 0) -> tuple[Any, int]:
    """Minimal RFC 8949 CBOR decoder for WebAuthn attestationObject and COSE keys."""
    if _depth > 8:
        raise ValueError("CBOR nesting too deep")
    if offset >= len(data):
        raise ValueError("truncated CBOR")
    initial = data[offset]
    offset += 1
    major = initial >> 5
    ai = initial & 0x1F

    def _read_arg(add: int, pos: int) -> tuple[int, int]:
        if add < 24:
            return add, pos
        if add == 24 and pos + 1 <= len(data):
            return data[pos], pos + 1
        if add == 25 and pos + 2 <= len(data):
            return int.from_bytes(data[pos : pos + 2], "big"), pos + 2
        if add == 26 and pos + 4 <= len(data):
            return int.from_bytes(data[pos : pos + 4], "big"), pos + 4
        raise ValueError("unsupported CBOR argument")

    if major == 7:
        if ai == 20:
            return False, offset
        if ai == 21:
            return True, offset
        if ai == 22:
            return None, offset
        raise ValueError("unsupported CBOR simple value")

    arg, offset = _read_arg(ai, offset)
    if major == 0:
        return arg, offset
    if major == 1:
        return -1 - arg, offset
    if major == 2:
        end = offset + arg
        if end > len(data):
            raise ValueError("truncated CBOR bstr")
        return data[offset:end], end
    if major == 3:
        end = offset + arg
        if end > len(data):
            raise ValueError("truncated CBOR tstr")
        return data[offset:end].decode("utf-8"), end
    if major == 4:
        arr: list[Any] = []
        for _ in range(arg):
            val, offset = _decode_cbor_item(data, offset, _depth + 1)
            arr.append(val)
        return arr, offset
    if major == 5:
        out: dict[Any, Any] = {}
        for _ in range(arg):
            k, offset = _decode_cbor_item(data, offset, _depth + 1)
            if not isinstance(k, (int, str, bytes)):
                raise ValueError("unsupported CBOR map key type")
            v, offset = _decode_cbor_item(data, offset, _depth + 1)
            out[k] = v
        return out, offset
    raise ValueError("unsupported CBOR major type")


def _cose_map_to_spki_b64(cose: Any) -> str:
    if not isinstance(cose, dict):
        raise ValueError("invalid COSE key structure")
    # RFC 8152 COSE_Key for EC2 (kty=2), ES256 (alg=-7), P-256 (crv=1), x=(-2), y=(-3)
    if cose.get(1) != 2 or cose.get(-1) != 1 or cose.get(3) not in (None, -7):
        raise ValueError("COSE key must be EC2 P-256 (ES256)")
    x_bytes, y_bytes = cose.get(-2), cose.get(-3)
    if not isinstance(x_bytes, bytes) or not isinstance(y_bytes, bytes) or len(x_bytes) != 32 or len(y_bytes) != 32:
        raise ValueError("COSE P-256 key coordinates must be 32-byte byte strings")
    spki_der = _P256_SPKI_PREFIX + b"\x04" + x_bytes + y_bytes
    return validate_p256_spki_b64(base64.b64encode(spki_der).decode("ascii"))


def validate_passkey_public_key_b64(public_key_b64: str) -> str:
    """Validate a P-256 passkey public key in either SPKI DER or COSE CBOR (EC2 ES256) format.

    Returns the canonical padded standard base64 SPKI DER representation.
    """
    if not isinstance(public_key_b64, str) or not public_key_b64.strip():
        raise ValueError("passkey public key must be a non-empty SPKI or COSE P-256 key")
    try:
        return validate_p256_spki_b64(public_key_b64)
    except ValueError:
        pass
    try:
        raw = _b64_decode_any(public_key_b64)
        cose, end = _decode_cbor_item(raw, 0)
    except Exception as exc:
        raise ValueError("passkey public key is neither valid SPKI DER nor valid COSE P-256") from exc
    if end != len(raw):
        raise ValueError("trailing bytes in COSE key")
    return _cose_map_to_spki_b64(cose)


def verify_webauthn_registration(
    *,
    attestation_object_b64: str,
    client_data_json_b64: str,
    expected_origin: str,
    expected_rp_id: str,
    expected_challenge_bytes: bytes,
) -> tuple[bool, str, str, str, str]:
    """Verify a WebAuthn passkey registration (attestationObject + clientDataJSON).

    Checks type=='webauthn.create', crossOrigin!=True, origin, rpIdHash, UP+UV+AT flags,
    and extracts the attested credential ID + canonical P-256 SPKI key from authData.

    Returns ``(ok, credential_id_b64url, spki_b64, fmt, aaguid_hex)``.
    """
    fail = (False, "", "", "", "")
    if not expected_origin or not expected_origin.strip() or not expected_challenge_bytes:
        return fail
    try:
        from urllib.parse import urlsplit

        att_raw = _b64_decode_any(attestation_object_b64)
        client_raw = _b64_decode_any(client_data_json_b64)
        client_data: dict[str, Any] = json.loads(client_raw.decode("utf-8"))
        att_obj, end = _decode_cbor_item(att_raw, 0)
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError, RuntimeError, RecursionError):
        return fail

    if end != len(att_raw) or not isinstance(att_obj, dict) or not isinstance(client_data, dict):
        return fail
    if client_data.get("type") != "webauthn.create":
        return fail
    if client_data.get("crossOrigin") is True:
        return fail

    origin_host = (urlsplit(expected_origin.strip()).hostname or "").lower()
    rp_id = (expected_rp_id or origin_host).strip().lower()
    if not origin_host or not rp_id or rp_id != origin_host:
        return fail

    got_origin = str(client_data.get("origin") or "").rstrip("/").lower()
    if got_origin != expected_origin.strip().rstrip("/").lower():
        return fail

    got_challenge = str(client_data.get("challenge") or "")
    expected_b64url = base64.urlsafe_b64encode(expected_challenge_bytes).decode("ascii").rstrip("=")
    if not hmac.compare_digest(got_challenge, expected_b64url):
        return fail

    auth_data = att_obj.get("authData")
    fmt = str(att_obj.get("fmt") or "none").strip()
    if not isinstance(auth_data, bytes) or len(auth_data) < 55:
        return fail

    expected_rp_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    if not hmac.compare_digest(auth_data[:32], expected_rp_hash):
        return fail

    flags = auth_data[32]
    # Require UP (0x01), UV (0x04), and AT (0x40 - attested credential data present)
    if not (flags & 0x01) or not (flags & 0x04) or not (flags & 0x40):
        return fail

    aaguid_hex = auth_data[37:53].hex()
    cred_len = int.from_bytes(auth_data[53:55], "big")
    if cred_len <= 0 or cred_len > 1024 or 55 + cred_len >= len(auth_data):
        return fail
    cred_id_bytes = auth_data[55 : 55 + cred_len]
    cose_offset = 55 + cred_len
    try:
        cose_map, _cose_end = _decode_cbor_item(auth_data, cose_offset)
        canonical_spki = _cose_map_to_spki_b64(cose_map)
    except (ValueError, TypeError, RuntimeError, RecursionError):
        return fail

    cred_id_b64url = base64.urlsafe_b64encode(cred_id_bytes).decode("ascii").rstrip("=")
    return (True, cred_id_b64url, canonical_spki, fmt, aaguid_hex)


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


def verify_p256_signature(public_key_b64: str, message: bytes, signature_b64: str) -> bool:
    """Verify an ECDSA-P256-SHA256 signature (raw 64-byte r||s or DER) against a base64 SPKI public key."""
    try:
        require_cryptography()
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, utils
    except (ImportError, RuntimeError):
        return False

    try:
        validate_p256_spki_b64(public_key_b64)
        der_key = _b64_decode_any(public_key_b64)
        sig_bytes = _b64_decode_any(signature_b64)
        pub = serialization.load_der_public_key(der_key)
    except (ValueError, TypeError, RuntimeError):
        return False

    if not isinstance(pub, ec.EllipticCurvePublicKey) or not isinstance(pub.curve, ec.SECP256R1):
        return False
    parsed = _parse_ecdsa_sig(sig_bytes)
    if parsed is None:
        return False
    try:
        der_sig = utils.encode_dss_signature(parsed[0], parsed[1])
        pub.verify(der_sig, message, ec.ECDSA(hashes.SHA256()))
        return True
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
    expected_rp_id: str = "",
    previous_sign_count: int = 0,
) -> tuple[bool, int]:
    """Verify a WebAuthn assertion with UP (0x01), UV (0x04), origin, rpIdHash checks, and sign-count.

    Returns ``(verified, new_sign_count)`` where *new_sign_count* is the parsed
    authenticator sign count on success, or ``0`` on failure.
    """
    if not expected_origin or not expected_origin.strip():
        return (False, 0)
    try:
        from urllib.parse import urlsplit

        auth_data = _b64_decode_any(authenticator_data_b64)
        client_data_raw = _b64_decode_any(client_data_json_b64)
        client_data: dict[str, Any] = json.loads(client_data_raw.decode("utf-8"))
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
        return (False, 0)

    if not isinstance(client_data, dict) or len(auth_data) < 37:
        return (False, 0)

    # crossOrigin MUST NOT be True (phishing protection)
    if client_data.get("crossOrigin") is True:
        return (False, 0)

    # Resolve rp_id and verify it matches the expected origin's hostname
    origin_host = (urlsplit(expected_origin.strip()).hostname or "").lower()
    if not origin_host:
        return (False, 0)
    if expected_rp_id and expected_rp_id.strip():
        rp_id = expected_rp_id.strip().lower()
        if rp_id != origin_host:
            return (False, 0)
    else:
        rp_id = origin_host

    # First 32 bytes of authenticatorData must match SHA-256(rpId)
    expected_rp_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    if not hmac.compare_digest(auth_data[:32], expected_rp_hash):
        return (False, 0)

    flags = auth_data[32]
    # Bit 0 (0x01): User Present (UP); Bit 2 (0x04): User Verified (UV)
    if not (flags & 0x01) or not (flags & 0x04):
        return (False, 0)

    # Parse and check sign count (must never go backwards; non-zero counters must advance)
    sign_count = int.from_bytes(auth_data[33:37], "big")
    if sign_count < previous_sign_count:
        return (False, 0)
    if previous_sign_count > 0 and sign_count <= previous_sign_count:
        return (False, 0)

    if client_data.get("type") != "webauthn.get":
        return (False, 0)

    got_origin = str(client_data.get("origin") or "").rstrip("/").lower()
    if got_origin != expected_origin.strip().rstrip("/").lower():
        return (False, 0)

    got_challenge = str(client_data.get("challenge") or "")
    expected_b64url = base64.urlsafe_b64encode(expected_challenge.encode("utf-8")).decode("ascii").rstrip("=")
    if not (
        hmac.compare_digest(got_challenge, expected_b64url)
        or hmac.compare_digest(got_challenge, expected_challenge)
    ):
        return (False, 0)

    signed_payload = auth_data + hashlib.sha256(client_data_raw).digest()
    if not verify_p256_signature(public_key_b64, signed_payload, signature_b64):
        return (False, 0)

    return (True, sign_count)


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

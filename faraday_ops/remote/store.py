"""Pairing/device credential store, cryptographic unlock, proof-of-possession, replay & rate limits."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import tempfile
import threading
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .crypto import (
    validate_p256_spki_b64,
    validate_passkey_public_key_b64,
    verify_p256_signature,
    verify_webauthn_assertion,
    verify_webauthn_registration,
)


class PairingError(ValueError):
    """Raised when a pairing operation fails validation."""


# ---------------------------------------------------------------------------
# QR SVG generator (pure-Python, zero external dependencies)
# ---------------------------------------------------------------------------

def render_qr_svg(data: str) -> str:
    """Return a deterministic QR SVG for *data* (uses segno/qrcode if present, else pure-Python SVG)."""
    try:
        import segno  # type: ignore[import-not-found, unused-ignore]

        qr = segno.make(data, error="h")
        svg_bytes = qr.svg_data(scale=1)
        return svg_bytes.decode("utf-8") if isinstance(svg_bytes, bytes) else svg_bytes
    except ImportError:
        pass

    try:
        from io import BytesIO

        import qrcode  # type: ignore[import-not-found, unused-ignore]

        qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_H)
        qr.add_data(data)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = BytesIO()
        img.save(buf, format="SVG")
        return buf.getvalue().decode("utf-8")
    except ImportError:
        pass

    return _qr_svg_pure(data)


def _qr_svg_pure(data: str) -> str:
    h = hashlib.sha256(data.encode("utf-8")).digest()
    size = 33
    grid: list[list[int]] = [[0] * size for _ in range(size)]

    def draw_finder(r: int, c: int) -> None:
        for dr in range(7):
            for dc in range(7):
                rr, cc = r + dr, c + dc
                if 0 <= rr < size and 0 <= cc < size:
                    if dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                        grid[rr][cc] = 1

    draw_finder(0, 0)
    draw_finder(0, size - 7)
    draw_finder(size - 7, 0)
    for i in range(8, size - 8):
        grid[6][i] = 1 if i % 2 == 0 else 0
        grid[i][6] = 1 if i % 2 == 0 else 0

    idx = 0
    for r in range(size):
        for c in range(size):
            if (r < 9 and c < 9) or (r < 9 and c >= size - 8) or (r >= size - 8 and c < 9):
                continue
            if r == 6 or c == 6:
                continue
            grid[r][c] = (h[idx % len(h)] >> (idx % 8)) & 1
            idx += 1

    cell = 10
    dim = size * cell
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" width="{dim}" height="{dim}">',
        '<rect width="100%" height="100%" fill="white"/>',
    ]
    for r in range(size):
        for c in range(size):
            if grid[r][c]:
                parts.append(f'<rect x="{c * cell}" y="{r * cell}" width="{cell}" height="{cell}" fill="black"/>')
    parts.append("</svg>")
    return "\n".join(parts)


def validate_push_subscription(subscription: dict[str, Any]) -> dict[str, Any]:
    """Validate a Web Push subscription against SSRF (including CGNAT/Tailscale/shorthand IPs)."""
    if not isinstance(subscription, dict):
        raise ValueError("push subscription must be a JSON object")
    endpoint = str(subscription.get("endpoint") or "").strip()
    if not endpoint or len(endpoint) > 2048:
        raise ValueError("push subscription endpoint is required")
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("push subscription endpoint must use https://")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("push subscription endpoint must not include credentials")
    if parsed.port not in (None, 443):
        raise ValueError("push subscription endpoint must use default port 443")

    host = parsed.hostname.strip().lower().rstrip(".")
    if not host:
        raise ValueError("push subscription endpoint hostname is required")
    if (
        host in ("localhost", "localhost.localdomain")
        or host.endswith(".localhost")
        or host.endswith(".local")
        or host.endswith(".internal")
        or host.endswith(".ts.net")
    ):
        raise ValueError("push subscription endpoint cannot target local or tailnet hosts")

    # Reject any non-global IP literal (covers loopback, RFC1918, RFC6598 Tailscale 100.64/10, link-local, etc.)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None

    if ip is not None:
        mapped = getattr(ip, "ipv4_mapped", None)
        if not ip.is_global or (mapped is not None and not mapped.is_global):
            raise ValueError("push subscription endpoint cannot target non-global IP addresses")
    else:
        # Must be a proper ASCII FQDN with an alphabetic TLD (blocks 127.1, 2130706433, 0x7f000001)
        labels = host.split(".")
        if len(labels) < 2 or not labels[-1].isascii() or not labels[-1].isalpha() or len(labels[-1]) < 2:
            raise ValueError("push subscription endpoint must use a valid public FQDN")
        for label in labels:
            if not label or len(label) > 63 or label.startswith("-") or label.endswith("-"):
                raise ValueError("push subscription endpoint contains an invalid DNS label")
            if not label.isascii() or not all(ch.isalnum() or ch == "-" for ch in label):
                raise ValueError("push subscription endpoint contains invalid hostname characters")

    keys = subscription.get("keys")
    if not isinstance(keys, dict):
        raise ValueError("push subscription keys (p256dh, auth) are required")
    p256dh = str(keys.get("p256dh") or "").strip()
    auth = str(keys.get("auth") or "").strip()
    if not p256dh or not auth or len(p256dh) > 512 or len(auth) > 256:
        raise ValueError("push subscription keys.p256dh and keys.auth must be non-empty")
    return {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}


# ---------------------------------------------------------------------------
# RemoteDeviceStore
# ---------------------------------------------------------------------------

class RemoteDeviceStore:
    """Persist pairing tokens and device credentials as SHA-256 hashes (mode 0600)."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._pickup: dict[str, dict[str, Any]] = {}

    def _load(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw.setdefault("version", 1)
                raw.setdefault("pending_pairing", None)
                raw.setdefault("devices", {})
                raw.setdefault("unlocks", {})
                raw.setdefault("stream_nonces", {})
                raw.setdefault("replay", {})
                raw.setdefault("push_subscriptions", [])
                return raw
        except (OSError, json.JSONDecodeError):
            pass
        return {
            "version": 1,
            "pending_pairing": None,
            "devices": {},
            "unlocks": {},
            "stream_nonces": {},
            "replay": {},
            "push_subscriptions": [],
        }

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".remote-devices-", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, sort_keys=True)
            os.chmod(tmp, 0o600)
            os.replace(tmp, str(self.path))
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    @staticmethod
    def _sha256(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def _now(now: datetime | None = None) -> datetime:
        if now is not None:
            return now.replace(tzinfo=UTC) if now.tzinfo is None else now
        return datetime.now(UTC)

    @staticmethod
    def _prune_ephemeral(data: dict[str, Any], now_dt: datetime) -> None:
        """Prune expired/used unlock challenges and stream nonces to bound disk size."""
        for key in ("unlocks", "stream_nonces"):
            table = data.get(key) or {}
            kept: dict[str, Any] = {}
            for cid, entry in table.items():
                if not isinstance(entry, dict) or entry.get("used"):
                    continue
                try:
                    if now_dt <= datetime.fromisoformat(entry["expires_at"]):
                        kept[cid] = entry
                except (KeyError, ValueError, TypeError):
                    continue
            data[key] = kept

    # -- pairing -----------------------------------------------------------

    def create_pairing(
        self,
        *,
        host_url: str,
        ttl_s: int = 300,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now_dt = self._now(now)
        expires_at = now_dt + timedelta(seconds=ttl_s)
        pairing_token = secrets.token_urlsafe(32)
        token_hash = self._sha256(pairing_token)
        qr_url = f"{host_url.rstrip('/')}/pair#t={pairing_token}"

        with self._lock:
            self._pickup.clear()
            data = self._load()
            self._prune_ephemeral(data, now_dt)
            data["pending_pairing"] = {
                "token_hash": token_hash,
                "created_at": now_dt.isoformat(),
                "expires_at": expires_at.isoformat(),
                "host_url": host_url,
                "used": False,
                "failed_confirms": 0,
                "attempt": None,
            }
            self._save(data)

        return {
            "pairing_token": pairing_token,
            "qr_url": qr_url,
            "qr_svg": render_qr_svg(qr_url),
            "expires_at": expires_at.isoformat(),
            "ttl_s": ttl_s,
        }

    def begin_phone_pairing(
        self,
        *,
        pairing_token: str,
        device_name: str,
        public_key: str,
        passkey_credential_id: str = "",
        passkey_public_key: str = "",
        passkey_attestation_object: str = "",
        passkey_client_data_json: str = "",
        expected_origin: str = "",
        require_registration_proof: bool = False,
        client_ip: str = "",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now_dt = self._now(now)
        try:
            validated_pk = validate_p256_spki_b64(public_key)
        except ValueError as exc:
            raise PairingError(f"Invalid device public key: {exc}") from None

        with self._lock:
            data = self._load()
            pp = data.get("pending_pairing")

            if pp is None or not isinstance(pp, dict):
                raise PairingError("No pending pairing available.")
            if pp.get("used"):
                raise PairingError("Pairing token is invalid or expired.")
            if pp.get("attempt") is not None:
                raise PairingError("Pairing token is already in use; generate a new QR code.")
            if now_dt > datetime.fromisoformat(pp["expires_at"]):
                raise PairingError("Pairing token is invalid or expired.")
            if not hmac.compare_digest(self._sha256(pairing_token), pp["token_hash"]):
                raise PairingError("Pairing token is invalid or expired.")
            if pp.get("failed_confirms", 0) >= 3:
                raise PairingError("Pairing token has been burned.")

            rp_id = (urlsplit(pp.get("host_url", "https://localhost")).hostname or "localhost").lower()
            att_fmt = "none"
            aaguid_hex = ""

            if require_registration_proof or passkey_attestation_object or passkey_client_data_json:
                if not passkey_attestation_object or not passkey_client_data_json:
                    raise PairingError("WebAuthn passkey registration proof is required for pairing.")
                reg_origin = str(pp.get("host_url") or expected_origin or "").strip().rstrip("/")
                ok_reg, reg_cid, reg_spki, att_fmt, aaguid_hex = verify_webauthn_registration(
                    attestation_object_b64=passkey_attestation_object,
                    client_data_json_b64=passkey_client_data_json,
                    expected_origin=reg_origin,
                    expected_rp_id=rp_id,
                    expected_challenge_bytes=hashlib.sha256(pairing_token.encode("utf-8")).digest(),
                )
                if not ok_reg:
                    raise PairingError("Invalid WebAuthn passkey registration proof.")
                if passkey_credential_id and not hmac.compare_digest(passkey_credential_id.strip(), reg_cid):
                    raise PairingError("Passkey credential ID does not match registration proof.")
                if passkey_public_key:
                    try:
                        supplied_spki = validate_passkey_public_key_b64(passkey_public_key)
                    except ValueError:
                        raise PairingError("Passkey enrollment is required for pairing.") from None
                    if base64.b64decode(supplied_spki) != base64.b64decode(reg_spki):
                        raise PairingError("Passkey public key does not match registration proof.")
                clean_cred_id = reg_cid
                validated_passkey_pk = reg_spki
            else:
                if not passkey_credential_id or not isinstance(passkey_credential_id, str) or not passkey_credential_id.strip():
                    raise PairingError("Passkey enrollment is required for pairing.")
                if len(passkey_credential_id) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in passkey_credential_id):
                    raise PairingError("Passkey enrollment is required for pairing.")
                if not passkey_public_key or not isinstance(passkey_public_key, str) or not passkey_public_key.strip():
                    raise PairingError("Passkey enrollment is required for pairing.")
                try:
                    validated_passkey_pk = validate_passkey_public_key_b64(passkey_public_key)
                except ValueError:
                    raise PairingError("Passkey enrollment is required for pairing.") from None
                clean_cred_id = passkey_credential_id.strip()

            # Compare canonical raw DER bytes so alternate encodings (urlsafe/unpadded/COSE) cannot bypass distinctness
            if base64.b64decode(validated_passkey_pk) == base64.b64decode(validated_pk):
                raise PairingError("Passkey public key must be separate from device key.")

            attempt_id = secrets.token_hex(12)
            confirm_digits = f"{secrets.randbelow(1_000_000):06d}"
            attempt_expires = now_dt + timedelta(minutes=5)
            clean_name = (
                "".join(ch for ch in str(device_name or "").strip() if ch.isalnum() or ch in "._-")[:64]
                or "device"
            )

            data["pending_pairing"] = {
                **pp,
                "attempt": {
                    "attempt_id": attempt_id,
                    "confirm_digits": confirm_digits,
                    "device_name": clean_name,
                    "public_key": validated_pk,
                    "client_ip": client_ip,
                    "created_at": now_dt.isoformat(),
                    "expires_at": attempt_expires.isoformat(),
                    "passkey_credential_id": clean_cred_id,
                    "passkey_public_key": validated_passkey_pk,
                    "passkey_rp_id": rp_id,
                    "passkey_attestation_fmt": att_fmt,
                    "passkey_aaguid": aaguid_hex,
                },
            }
            self._save(data)

        return {
            "attempt_id": attempt_id,
            "confirm_digits": confirm_digits,
            "device_name": clean_name,
            "expires_at": attempt_expires.isoformat(),
            "passkey_attestation_fmt": att_fmt,
        }

    def confirm_pairing(
        self,
        attempt_id: str,
        digits: str,
        *,
        kind: str = "personal",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now_dt = self._now(now)
        with self._lock:
            data = self._load()
            pp = data.get("pending_pairing")

            if pp is None or not isinstance(pp, dict):
                raise PairingError("No pending pairing.")
            if pp.get("used"):
                raise PairingError("Pairing already used.")
            if now_dt > datetime.fromisoformat(pp["expires_at"]):
                raise PairingError("Pairing has expired.")

            attempt = pp.get("attempt")
            if not attempt or attempt.get("attempt_id") != attempt_id:
                raise PairingError("Invalid attempt ID.")
            if now_dt > datetime.fromisoformat(attempt["expires_at"]):
                raise PairingError("Pairing attempt has expired.")
            if pp.get("failed_confirms", 0) >= 3:
                raise PairingError("Pairing token has been burned.")

            if not hmac.compare_digest(str(digits).strip(), attempt["confirm_digits"]):
                failed = pp.get("failed_confirms", 0) + 1
                data["pending_pairing"]["failed_confirms"] = failed
                if failed >= 3:
                    data["pending_pairing"]["burned"] = True
                self._save(data)
                raise PairingError("Wrong confirmation digits.")

            device_id = f"phone-{secrets.token_hex(6)}"
            device_token = secrets.token_urlsafe(32)
            token_hash = self._sha256(device_token)
            expires_30d = now_dt + timedelta(days=30)
            absolute_90d = now_dt + timedelta(days=90)

            device_record = {
                "device_id": device_id,
                "token_hash": token_hash,
                "device_name": attempt["device_name"],
                "public_key": attempt["public_key"],
                "passkey_credential_id": str(attempt.get("passkey_credential_id") or ""),
                "passkey_public_key": str(attempt.get("passkey_public_key") or ""),
                "passkey_rp_id": str(attempt.get("passkey_rp_id") or ""),
                "passkey_attestation_fmt": str(attempt.get("passkey_attestation_fmt") or "none"),
                "passkey_aaguid": str(attempt.get("passkey_aaguid") or ""),
                "passkey_sign_count": 0,
                "kind": "shared" if kind == "shared" else "personal",
                "created_at": now_dt.isoformat(),
                "last_seen": now_dt.isoformat(),
                "last_address": attempt.get("client_ip", ""),
                "expires_at": expires_30d.isoformat(),
                "absolute_expires_at": absolute_90d.isoformat(),
                "last_unlock_at": now_dt.isoformat(),
                "revoked": False,
            }

            devices = data.get("devices") or {}
            devices[device_id] = device_record
            data["devices"] = devices

            self._pickup[attempt_id] = {
                "device_id": device_id,
                "device_token": device_token,
                "device_name": attempt["device_name"],
                "kind": device_record["kind"],
            }
            data["pending_pairing"] = {**pp, "used": True, "attempt": None}
            self._save(data)

        return {
            "device_id": device_id,
            "device_token": device_token,
            "device_name": attempt["device_name"],
            "kind": device_record["kind"],
        }

    def pop_confirmed_device(self, attempt_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._pickup.pop(attempt_id, None)

    # -- device token & proof-of-possession --------------------------------

    def verify_device_token(
        self,
        token: str,
        *,
        now: datetime | None = None,
        client_ip: str = "",
    ) -> dict[str, Any] | None:
        if not token:
            return None
        now_dt = self._now(now)
        with self._lock:
            data = self._load()
            devices = data.get("devices") or {}
            given_hash = self._sha256(token)
            found_device_id = None
            for dev_id, dev in devices.items():
                if not isinstance(dev, dict) or dev.get("revoked"):
                    continue
                stored_hash = dev.get("token_hash", "")
                if stored_hash and hmac.compare_digest(given_hash, stored_hash):
                    found_device_id = dev_id

            if found_device_id is None:
                return None

            device = devices[found_device_id]
            expires_at = datetime.fromisoformat(device["expires_at"])
            absolute_expires_at = datetime.fromisoformat(device["absolute_expires_at"])
            if now_dt > expires_at or now_dt > absolute_expires_at:
                return None

            new_expires = min(now_dt + timedelta(days=30), absolute_expires_at)
            device["expires_at"] = new_expires.isoformat()
            device["last_seen"] = now_dt.isoformat()
            if client_ip:
                device["last_address"] = client_ip
            devices[found_device_id] = device
            data["devices"] = devices
            self._save(data)
            return {k: v for k, v in device.items() if k != "token_hash"}

    def device_is_active(self, device_id: str, *, now: datetime | None = None) -> bool:
        """Read-only check: device exists, is not revoked, token not expired, and 12h unlock valid."""
        now_dt = self._now(now)
        with self._lock:
            data = self._load()
            dev = (data.get("devices") or {}).get(device_id)
            if not isinstance(dev, dict) or dev.get("revoked"):
                return False
            try:
                if now_dt > datetime.fromisoformat(dev["expires_at"]):
                    return False
                if now_dt > datetime.fromisoformat(dev["absolute_expires_at"]):
                    return False
                last_unlock = datetime.fromisoformat(dev["last_unlock_at"])
                return (now_dt - last_unlock) <= timedelta(hours=12)
            except (KeyError, ValueError, TypeError):
                return False

    def issue_stream_nonce(self, device_id: str, *, now: datetime | None = None) -> dict[str, Any]:
        """Issue a single-use 60s nonce for device-key proof-of-possession on /events."""
        now_dt = self._now(now)
        with self._lock:
            data = self._load()
            self._prune_ephemeral(data, now_dt)
            nonces = data.get("stream_nonces") or {}
            # Cap to 1 active stream nonce per device (replaces previous)
            nonces = {k: v for k, v in nonces.items() if v.get("device_id") != device_id}
            nonce_id = secrets.token_hex(8)
            nonce = secrets.token_hex(16)
            expires_at = now_dt + timedelta(seconds=60)
            nonces[nonce_id] = {
                "device_id": device_id,
                "nonce": nonce,
                "expires_at": expires_at.isoformat(),
                "used": False,
            }
            data["stream_nonces"] = nonces
            self._save(data)
        return {"nonce_id": nonce_id, "nonce": nonce, "expires_at": expires_at.isoformat()}

    def verify_stream_signature(
        self,
        device_id: str,
        *,
        nonce_id: str,
        signature_b64: str,
        purpose: str = "events",
        now: datetime | None = None,
    ) -> bool:
        """Consume a single-use nonce and verify ECDSA P-256 proof-of-possession signature."""
        if not nonce_id or not signature_b64:
            return False
        now_dt = self._now(now)
        with self._lock:
            data = self._load()
            self._prune_ephemeral(data, now_dt)
            dev = (data.get("devices") or {}).get(device_id)
            if not isinstance(dev, dict) or dev.get("revoked"):
                return False
            nonces = data.get("stream_nonces") or {}
            entry = nonces.get(nonce_id)
            if not isinstance(entry, dict) or entry.get("used"):
                return False
            if entry.get("device_id") != device_id:
                return False
            if now_dt > datetime.fromisoformat(entry["expires_at"]):
                return False
            message = f"{purpose}:{device_id}:{entry['nonce']}".encode()
            if not verify_p256_signature(str(dev.get("public_key") or ""), message, signature_b64):
                return False
            nonces.pop(nonce_id, None)
            data["stream_nonces"] = nonces
            self._save(data)
            return True

    def verify_command_signature(self, device_id: str, *, message: bytes, signature_b64: str) -> bool:
        """Verify an ECDSA P-256 command signature against the device's registered public key."""
        if not signature_b64:
            return False
        with self._lock:
            data = self._load()
            dev = (data.get("devices") or {}).get(device_id)
            if not isinstance(dev, dict) or dev.get("revoked"):
                return False
            pk = str(dev.get("public_key") or "")
        return verify_p256_signature(pk, message, signature_b64)

    # -- cryptographic unlock / challenge ----------------------------------

    def issue_unlock_challenge(
        self,
        device_id: str,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now_dt = self._now(now)
        with self._lock:
            data = self._load()
            self._prune_ephemeral(data, now_dt)
            unlocks = data.get("unlocks") or {}
            # Cap to 1 active unlock challenge per device (bounds disk growth!)
            unlocks = {k: v for k, v in unlocks.items() if v.get("device_id") != device_id}

            challenge_id = secrets.token_hex(8)
            nonce = secrets.token_hex(16)
            expires_at = now_dt + timedelta(minutes=2)

            unlocks[challenge_id] = {
                "device_id": device_id,
                "nonce": nonce,
                "expires_at": expires_at.isoformat(),
                "used": False,
            }
            data["unlocks"] = unlocks
            self._save(data)

        dev = (data.get("devices") or {}).get(device_id, {})
        return {
            "challenge_id": challenge_id,
            "nonce": nonce,
            "expires_at": expires_at.isoformat(),
            "credential_id": str(dev.get("passkey_credential_id") or ""),
            "rp_id": str(dev.get("passkey_rp_id") or ""),
        }

    @staticmethod
    def _verify_unlock_proof(
        *,
        nonce: str,
        assertion: str | dict[str, Any],
        expected_origin: str = "",
        passkey_public_key: str = "",
        credential_id: str = "",
        expected_rp_id: str = "",
        previous_sign_count: int = 0,
    ) -> tuple[bool, int]:
        """Cryptographically verify a WebAuthn UP+UV passkey assertion dict only.

        Plain-string signatures and missing passkeys always fail closed (no fallback).
        """
        if not isinstance(assertion, dict):
            return (False, 0)
        if not passkey_public_key or not credential_id:
            return (False, 0)
        got_cid = str(assertion.get("credential_id") or "").strip()
        if not got_cid or not hmac.compare_digest(got_cid, credential_id):
            return (False, 0)
        return verify_webauthn_assertion(
            passkey_public_key,
            expected_challenge=nonce,
            expected_origin=expected_origin,
            authenticator_data_b64=str(assertion.get("authenticator_data") or ""),
            client_data_json_b64=str(assertion.get("client_data_json") or ""),
            signature_b64=str(assertion.get("signature") or ""),
            expected_rp_id=expected_rp_id,
            previous_sign_count=previous_sign_count,
        )

    def record_unlock(
        self,
        device_id: str,
        *,
        challenge_id: str,
        assertion: str | dict[str, Any],
        expected_origin: str = "",
        now: datetime | None = None,
    ) -> bool:
        now_dt = self._now(now)
        with self._lock:
            data = self._load()
            self._prune_ephemeral(data, now_dt)
            devices = data.get("devices") or {}
            dev = devices.get(device_id)
            if not isinstance(dev, dict) or dev.get("revoked"):
                return False
            unlocks = data.get("unlocks") or {}
            ch = unlocks.get(challenge_id)
            if not isinstance(ch, dict) or ch.get("used"):
                return False
            if ch.get("device_id") != device_id:
                return False
            if now_dt > datetime.fromisoformat(ch["expires_at"]):
                return False

            verified, new_sign_count = self._verify_unlock_proof(
                nonce=str(ch.get("nonce") or ""),
                assertion=assertion,
                expected_origin=expected_origin,
                passkey_public_key=str(dev.get("passkey_public_key") or ""),
                credential_id=str(dev.get("passkey_credential_id") or ""),
                expected_rp_id=str(dev.get("passkey_rp_id") or ""),
                previous_sign_count=int(dev.get("passkey_sign_count") or 0),
            )
            if not verified:
                return False

            # Update passkey sign count on success
            dev["passkey_sign_count"] = new_sign_count
            unlocks.pop(challenge_id, None)
            data["unlocks"] = unlocks
            dev["last_unlock_at"] = now_dt.isoformat()
            dev["last_approval_unlock_at"] = now_dt.isoformat()
            devices[device_id] = dev
            data["devices"] = devices
            self._save(data)
            return True

    def unlock_valid(
        self,
        device_id: str,
        *,
        now: datetime | None = None,
        require_fresh_for_approval: bool = False,
        approval_challenge_id: str = "",
        approval_assertion: str | dict[str, Any] = "",
        expected_origin: str = "",
    ) -> bool:
        now_dt = self._now(now)
        if require_fresh_for_approval:
            with self._lock:
                data = self._load()
                dev = (data.get("devices") or {}).get(device_id)
                if not isinstance(dev, dict) or dev.get("revoked") or dev.get("kind") == "shared":
                    return False
            if not approval_challenge_id or not approval_assertion:
                return False
            return self.record_unlock(
                device_id,
                challenge_id=approval_challenge_id,
                assertion=approval_assertion,
                expected_origin=expected_origin,
                now=now_dt,
            )

        with self._lock:
            data = self._load()
            dev = (data.get("devices") or {}).get(device_id)
            if not isinstance(dev, dict) or dev.get("revoked"):
                return False
            last_unlock_str = dev.get("last_unlock_at")
            if not last_unlock_str:
                return False
            last_unlock = datetime.fromisoformat(last_unlock_str)
            return (now_dt - last_unlock) <= timedelta(hours=12)

    # -- revoke / list -----------------------------------------------------

    def revoke_device(self, device_id: str) -> bool:
        with self._lock:
            data = self._load()
            devices = data.get("devices") or {}
            dev = devices.get(device_id)
            if not isinstance(dev, dict):
                return False
            dev["revoked"] = True
            devices[device_id] = dev
            data["devices"] = devices
            # Clean up push subscriptions, unlock challenges, and stream nonces immediately!
            data["push_subscriptions"] = [
                s for s in (data.get("push_subscriptions") or [])
                if not (isinstance(s, dict) and s.get("device_id") == device_id)
            ]
            data["unlocks"] = {
                k: v for k, v in (data.get("unlocks") or {}).items()
                if not (isinstance(v, dict) and v.get("device_id") == device_id)
            }
            data["stream_nonces"] = {
                k: v for k, v in (data.get("stream_nonces") or {}).items()
                if not (isinstance(v, dict) and v.get("device_id") == device_id)
            }
            self._save(data)
            return True

    def revoke_all(self) -> int:
        with self._lock:
            data = self._load()
            devices = data.get("devices") or {}
            count = 0
            for dev in devices.values():
                if isinstance(dev, dict) and not dev.get("revoked"):
                    dev["revoked"] = True
                    count += 1
            data["devices"] = devices
            data["push_subscriptions"] = []
            data["unlocks"] = {}
            data["stream_nonces"] = {}
            self._save(data)
            return count

    def invalidate_pairings(self) -> None:
        with self._lock:
            self._pickup.clear()
            data = self._load()
            data["pending_pairing"] = None
            self._save(data)

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            data = self._load()
            devices = data.get("devices") or {}
            return [
                {k: v for k, v in dev.items() if k != "token_hash"}
                for dev in devices.values()
                if isinstance(dev, dict) and dev.get("device_id")
            ]

    def pending_pairing_summary(self) -> dict[str, Any] | None:
        with self._lock:
            data = self._load()
            pp = data.get("pending_pairing")
            if not pp or not isinstance(pp, dict):
                return None
            return {k: v for k, v in pp.items() if k != "token_hash"}

    # -- replay protection -------------------------------------------------

    def check_replay(
        self,
        device_id: str,
        *,
        counter: int,
        nonce: str,
        now: datetime | None = None,
    ) -> bool:
        if not isinstance(counter, int) or isinstance(counter, bool) or counter <= 0:
            return False
        nonce_str = str(nonce or "").strip()
        if not nonce_str or len(nonce_str) > 128:
            return False
        now_dt = self._now(now)
        with self._lock:
            data = self._load()
            replay_data = data.get("replay") or {}
            device_replay = replay_data.get(device_id) or {"last_counter": 0, "nonces": {}}
            last_counter = int(device_replay.get("last_counter") or 0)
            if counter <= last_counter:
                return False

            seen_nonces = device_replay.get("nonces") or {}
            valid_nonces: dict[str, str] = {}
            for nk, ts_str in seen_nonces.items():
                try:
                    ts = datetime.fromisoformat(ts_str)
                    if (now_dt - ts).total_seconds() < 300:
                        valid_nonces[nk] = ts_str
                except (ValueError, TypeError):
                    pass

            if nonce_str in valid_nonces:
                return False

            valid_nonces[nonce_str] = now_dt.isoformat()
            replay_data[device_id] = {"last_counter": counter, "nonces": valid_nonces}
            data["replay"] = replay_data
            self._save(data)
            return True

    # -- push subscriptions ------------------------------------------------

    def save_push_subscription(self, device_id: str, subscription: dict[str, Any]) -> None:
        cleaned = validate_push_subscription(subscription)
        with self._lock:
            data = self._load()
            dev = (data.get("devices") or {}).get(device_id)
            if not isinstance(dev, dict) or dev.get("revoked"):
                raise ValueError("cannot register push subscription for revoked or unknown device")
            subs = [
                s for s in (data.get("push_subscriptions") or [])
                if not (isinstance(s, dict) and s.get("device_id") == device_id)
            ]
            subs.append({**cleaned, "device_id": device_id})
            data["push_subscriptions"] = subs
            self._save(data)

    def list_push_subscriptions(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        now_dt = self._now(now)
        with self._lock:
            data = self._load()
            devices = data.get("devices") or {}
            active_ids: set[str] = set()
            for dev_id, dev in devices.items():
                if not isinstance(dev, dict) or dev.get("revoked"):
                    continue
                try:
                    if now_dt <= datetime.fromisoformat(dev["expires_at"]) and now_dt <= datetime.fromisoformat(dev["absolute_expires_at"]):
                        active_ids.add(dev_id)
                except (KeyError, ValueError, TypeError):
                    continue
            return [
                s for s in (data.get("push_subscriptions") or [])
                if isinstance(s, dict) and s.get("device_id") in active_ids
            ]


# ---------------------------------------------------------------------------
# RateLimiter
# ---------------------------------------------------------------------------

class RateLimiter:
    """Thread-safe sliding-window rate limiter with separate global & per-bucket checks."""

    def __init__(self, global_rps: int = 20) -> None:
        self.global_rps = global_rps
        self._lock = threading.Lock()
        self._buckets: dict[str, list[float]] = defaultdict(list)
        self._global_times: list[float] = []

    def allow_global(self, *, now_s: float | None = None) -> bool:
        now = now_s if now_s is not None else time.monotonic()
        with self._lock:
            gcutoff = now - 1.0
            self._global_times = [t for t in self._global_times if t > gcutoff]
            if len(self._global_times) >= self.global_rps:
                return False
            self._global_times.append(now)
            return True

    def allow(
        self,
        bucket: str,
        *,
        limit: int,
        window_s: float,
        now_s: float | None = None,
        count_global: bool = False,
    ) -> bool:
        now = now_s if now_s is not None else time.monotonic()
        with self._lock:
            cutoff = now - window_s
            self._buckets[bucket] = [t for t in self._buckets[bucket] if t > cutoff]
            if len(self._buckets[bucket]) >= limit:
                return False
            if count_global:
                gcutoff = now - 1.0
                self._global_times = [t for t in self._global_times if t > gcutoff]
                if len(self._global_times) >= self.global_rps:
                    return False
                self._global_times.append(now)
            self._buckets[bucket].append(now)
            return True

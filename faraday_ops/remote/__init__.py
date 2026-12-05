"""Remote Control — Tailscale-only phone pairing, cryptographic device auth, and SSE gateway."""

from __future__ import annotations

from .crypto import (
    generate_p256_keypair,
    sign_p256,
    validate_p256_spki_b64,
    verify_p256_signature,
    verify_webauthn_assertion,
)
from .gateway import RemoteBridge, RemoteGateway
from .manager import RemoteError, RemoteManager
from .net import (
    detect_tailscale_info,
    is_loopback_address,
    is_tailscale_address,
    validate_bind_address,
)
from .store import PairingError, RateLimiter, RemoteDeviceStore, render_qr_svg

__all__ = [
    "PairingError",
    "RateLimiter",
    "RemoteBridge",
    "RemoteDeviceStore",
    "RemoteError",
    "RemoteGateway",
    "RemoteManager",
    "detect_tailscale_info",
    "generate_p256_keypair",
    "is_loopback_address",
    "is_tailscale_address",
    "render_qr_svg",
    "sign_p256",
    "validate_bind_address",
    "validate_p256_spki_b64",
    "verify_p256_signature",
    "verify_webauthn_assertion",
]

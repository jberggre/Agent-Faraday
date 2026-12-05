"""Tailscale-only network guard: address validation and info detection."""

from __future__ import annotations

import ipaddress
import json
import subprocess
from collections.abc import Callable
from typing import Any


# Tailscale CGNAT ranges
_TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")
_TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")


def is_tailscale_address(addr: str) -> bool:
    """Return True only when *addr* falls inside a Tailscale IP range (no zone IDs)."""
    text = str(addr or "").strip()
    if not text or "%" in text:
        return False
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    if getattr(ip, "scope_id", None) is not None:
        return False
    return ip in _TAILSCALE_V4 or ip in _TAILSCALE_V6


def is_loopback_address(addr: str) -> bool:
    """Return True only for exact 127.0.0.1 or ::1 (no zone IDs)."""
    text = str(addr or "").strip()
    return text in ("127.0.0.1", "::1")


def validate_bind_address(host: str, *, allow_loopback: bool = True) -> str:
    """Validate a bind address for the remote-control gateway.

    Only Tailscale addresses are accepted unconditionally.  Loopback
    (127.0.0.1 / ::1) is allowed only when *allow_loopback* is True.
    Wildcards, LAN, public and invalid addresses raise ``ValueError``.
    """
    stripped = str(host or "").strip()
    if not stripped or "%" in stripped:
        raise ValueError(
            "Remote Control binds to a Tailscale address (or loopback in dev) only; address refused."
        )

    # Reject wildcards
    if stripped in ("0.0.0.0", "::"):
        raise ValueError(
            "Remote Control binds to a Tailscale address (or loopback in dev) only; address refused."
        )

    # Check for loopback
    if stripped in ("127.0.0.1", "::1"):
        if not allow_loopback:
            raise ValueError(
                "Remote Control binds to a Tailscale address (or loopback in dev) only; address refused."
            )
        return stripped

    # Reject anything outside the Tailscale CGNAT ranges (covers LAN, link-local, and public IPs)
    if not is_tailscale_address(stripped):
        raise ValueError(
            "Remote Control binds to a Tailscale address (or loopback in dev) only; address refused."
        )

    return stripped


def detect_tailscale_info(
    *,
    runner: Callable[[list[str]], tuple[int, str, str]] | None = None,
) -> dict[str, Any]:
    """Run ``tailscale status --json`` and extract Self info.

    Returns ``{"available": bool, "ip": str, "magicdns": str}``.
    """
    if runner is not None:
        code, stdout, stderr = runner(["tailscale", "status", "--json"])
    else:
        try:
            result = subprocess.run(
                ["tailscale", "status", "--json"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            code, stdout, _stderr = result.returncode, result.stdout, result.stderr
        except (FileNotFoundError, OSError):
            return {"available": False, "ip": "", "magicdns": ""}
        except subprocess.TimeoutExpired:
            return {"available": False, "ip": "", "magicdns": ""}

    if code != 0 or not stdout.strip():
        return {"available": False, "ip": "", "magicdns": ""}

    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return {"available": False, "ip": "", "magicdns": ""}

    self_info = data.get("Self")
    if not isinstance(self_info, dict):
        return {"available": False, "ip": "", "magicdns": ""}

    ips = self_info.get("TailscaleIPs") or []
    ip_str = ""
    for candidate in ips:
        if is_tailscale_address(candidate):
            # Prefer IPv4 first
            try:
                addr = ipaddress.ip_address(candidate)
                if addr.version == 4:
                    ip_str = candidate
                    break
            except ValueError:
                continue
    if not ip_str:
        for candidate in ips:
            if is_tailscale_address(candidate):
                ip_str = candidate
                break

    dns_name = (self_info.get("DNSName") or "").rstrip(".")

    return {
        "available": bool(ip_str),
        "ip": ip_str,
        "magicdns": dns_name,
    }

"""Control-plane helpers for tamper-evident audit logging and provider status."""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .. import paths
from ..providers_registry import providers_status
from ..security.hardening import ChainedAuditLog


def default_audit_log(home: Path | None = None) -> ChainedAuditLog:
    """Return the ChainedAuditLog stored in Faraday's private state directory."""
    root = Path(home) if home is not None else paths.home()
    return ChainedAuditLog(root / "state" / "audit-chain.jsonl")


def record_audit_event(
    event_type: str,
    actor: str,
    payload: Mapping[str, Any],
    *,
    home: Path | None = None,
) -> dict[str, Any] | None:
    """Append a redacted event to ChainedAuditLog without failing the caller on I/O errors."""
    log = default_audit_log(home=home)
    record_payload = {"actor": str(actor or "system"), **dict(payload)}
    try:
        return log.append(record_payload, event_type=event_type)
    except Exception:  # noqa: BLE001 - security audit recording must stay non-fatal to live handlers
        return None


def audit_status(*, home: Path | None = None, limit: int = 25) -> dict[str, Any]:
    """Verify the SHA-256 audit log chain and return recent redacted entries."""
    try:
        capped = max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        capped = 25
    log = default_audit_log(home=home)
    bundle = log.export_redacted_bundle()
    entries = list(bundle.get("entries") or [])
    if len(entries) > capped:
        entries = entries[-capped:]
    return {
        "ok": True,
        "valid": bool(bundle.get("chain_valid", False)),
        "reason": str(bundle.get("verification_reason") or ""),
        "count": int(bundle.get("entry_count") or 0),
        "head_hash": str(bundle.get("head_hash") or ""),
        "entries": entries,
    }


def providers_status_payload(cfg: Mapping[str, Any], *, home: Path | None = None) -> dict[str, Any]:
    """Return live capabilities and auth status for structured provider adapters."""
    return providers_status(cfg, home=home)

"""HTTP helpers for standing grants and outward approval cards."""
from __future__ import annotations

from typing import Any

from ..workbench.errors import WorkbenchError
from .security_api import record_audit_event


def list_standing_grants(wb: Any) -> dict[str, Any]:
    """Return active standing grants from the workbench store."""
    return {"ok": True, "grants": wb.standing_grants.list_grants()}


def revoke_standing_grant(wb: Any, body: Any) -> dict[str, Any]:
    """Revoke a standing grant by id and return the remaining grants."""
    data = body if isinstance(body, dict) else {}
    grant_id = str(data.get("grant_id") or "").strip()
    if not grant_id:
        raise WorkbenchError(400, "missing_grant_id", "grant_id is required")
    revoked = bool(wb.standing_grants.revoke(grant_id))
    record_audit_event("safety.standing_grant.revoked", "owner", {"grant_id": grant_id, "revoked": revoked})
    return {
        "ok": True,
        "revoked": revoked,
        "grants": wb.standing_grants.list_grants(),
    }


def list_outward_approvals(wb: Any) -> dict[str, Any]:
    """Return pending outward approval cards."""
    return {"ok": True, "cards": wb.list_outward_approvals()}


def decide_outward_approval(wb: Any, body: Any) -> dict[str, Any]:
    """Approve or deny an outward approval card, enforcing optional action digest verification."""
    data = body if isinstance(body, dict) else {}
    card_id = str(data.get("card_id") or "").strip()
    if not card_id:
        raise WorkbenchError(400, "missing_card_id", "card_id is required")
    decision = str(data.get("decision") or "").strip().lower()
    grant_standing = bool(data.get("grant_standing"))
    raw_digest = data.get("action_digest")
    if raw_digest is None:
        raw_digest = data.get("expected_digest")
    expected_digest = str(raw_digest) if raw_digest is not None else None

    result = wb.decide_outward_approval(
        card_id,
        decision,
        grant_standing=grant_standing,
        expected_digest=expected_digest,
    )
    if not result.get("ok"):
        err = str(result.get("error") or result.get("reason") or "outward_approval_failed")
        if err == "digest_mismatch":
            raise WorkbenchError(
                409,
                "digest_mismatch",
                "This action changed since approval was requested.",
            )
        if err == "unknown_card":
            raise WorkbenchError(404, "unknown_card", f"unknown outward approval card {card_id!r}")
        if err == "invalid_decision":
            raise WorkbenchError(400, "invalid_decision", "decision must be 'approve' or 'deny'")
        raise WorkbenchError(400, err, err)
    record_audit_event(
        "safety.outward_approval.decided",
        "owner",
        {
            "card_id": card_id,
            "decision": decision,
            "grant_standing": grant_standing,
            "digest_verified": bool(expected_digest),
        },
    )
    return result

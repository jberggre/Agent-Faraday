"""HTTP helpers for Faraday Box status, doctor checks, receipts, and profile updates."""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any

from ..box.hooks import check_promotion_ready
from ..box.install import get_profile, run_doctor, set_profile
from ..box.receipts import list_receipts
from .security_api import record_audit_event


def box_status(cfg: dict[str, Any], *, limit: int = 20) -> dict[str, Any]:
    """Return Box profile, doctor checks, recent receipts, and shim promotion status."""
    try:
        capped_limit = max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        capped_limit = 20
    promo = check_promotion_ready(cfg=cfg)
    if is_dataclass(promo) and not isinstance(promo, type):
        promotion = asdict(promo)
    elif isinstance(promo, dict):
        promotion = dict(promo)
    else:
        promotion = {"ready": bool(getattr(promo, "ready", False))}
    return {
        "ok": True,
        "profile": get_profile(cfg),
        "doctor": run_doctor(cfg),
        "receipts": list_receipts(limit=capped_limit),
        "promotion": promotion,
    }


def box_set_profile(cfg: dict[str, Any], body: Any) -> dict[str, Any]:
    """Validate and apply a Faraday Box preset name or settings dict."""
    data = body if isinstance(body, dict) else {}
    updates = data.get("profile")
    if updates in (None, "", {}):
        updates = data.get("settings")
    if isinstance(updates, str):
        updates = updates.strip()
        if not updates:
            raise ValueError("profile or settings is required")
    elif isinstance(updates, dict):
        if not updates:
            raise ValueError("profile or settings is required")
    else:
        raise ValueError("profile or settings is required")

    result = set_profile(updates, cfg=cfg)
    if not result.get("ok"):
        raise ValueError(str(result.get("error") or "invalid box profile"))
    cfg["box"] = dict(result["settings"])
    record_audit_event("box.profile.updated", "owner", {"profile": result.get("name")})
    return {**result, "status": box_status(cfg)}

"""Unified outward approval cards and revocable per-action/recipient standing grants."""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


OUTWARD_CARD_KINDS = frozenset({"send", "post", "sign", "delete", "create_account", "purchase"})

NEVER_STANDING_ACTIONS = frozenset({"purchase", "payment", "create_account", "delete", "money_transfer", "live_trading", "other_account"})


def can_offer_dont_ask_again(action_kind: str, recipients: list[str] | tuple[str, ...] | None = None) -> bool:
    """Return True when a standing grant *may* be offered for this action."""
    kind = action_kind.strip().lower()
    if not kind or kind in NEVER_STANDING_ACTIONS:
        return False
    if recipients is not None and len(recipients) == 0:
        return False
    return True


def build_approval_card(
    *,
    action_kind: str,
    recipients: list[str] | tuple[str, ...] = (),
    content: str = "",
    summary: str = "",
    item: str = "",
    store: str = "",
    total_with_fees: str = "",
    payment_method: str = "",
    approval_id: str = "",
) -> dict[str, Any]:
    """Build a unified outward approval card dict."""
    kind = action_kind.strip().lower()
    rec_list = list(recipients) if recipients else []
    allow_daa = can_offer_dont_ask_again(action_kind, rec_list)

    card: dict[str, Any] = {
        "kind": "outward",
        "id": approval_id or f"ap-{uuid.uuid4().hex[:12]}",
        "action_kind": kind,
        "recipients": rec_list,
        "content": content,
        "summary": summary,
        "allow_dont_ask_again": allow_daa,
        "status": "pending",
    }

    if kind == "purchase":
        card["item"] = item
        card["store"] = store
        card["total_with_fees"] = total_with_fees
        card["payment_method"] = payment_method

    return card


class StandingGrantStore:
    """Persisted store of per-action/recipient standing grants."""

    def __init__(self, path: Path) -> None:
        self.path = path
        if not self.path.exists():
            self._persist([])

    def _load(self) -> list[dict[str, Any]]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, FileNotFoundError):
            return []

    def _persist(self, grants: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        closed = False
        try:
            os.write(fd, json.dumps(grants, indent=2).encode("utf-8"))
            os.close(fd)
            closed = True
            os.replace(tmp_path, self.path)
        except Exception:
            if not closed:
                os.close(fd)
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def grant(self, action_kind: str, recipient: str) -> dict[str, Any]:
        kind = action_kind.strip().lower()
        rec = recipient.strip().lower()
        if not can_offer_dont_ask_again(kind):
            raise ValueError(f"Cannot grant standing approval for forbidden action kind: {kind}")
        if not rec:
            raise ValueError("Recipient must be non-empty")

        grants = self._load()
        record: dict[str, Any] = {
            "id": f"sg-{uuid.uuid4().hex[:12]}",
            "action_kind": kind,
            "recipient": rec,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        grants.append(record)
        self._persist(grants)
        return record

    def is_granted(self, action_kind: str, recipient: str) -> bool:
        kind = action_kind.strip().lower()
        rec = recipient.strip().lower()
        if not can_offer_dont_ask_again(kind):
            return False
        grants = self._load()
        for g in grants:
            if g.get("action_kind") == kind and g.get("recipient") == rec:
                return True
        return False

    def list_grants(self) -> list[dict[str, Any]]:
        grants = self._load()
        return [g for g in grants if can_offer_dont_ask_again(g.get("action_kind", ""))]

    def revoke(self, grant_id: str) -> bool:
        grants = self._load()
        before = len(grants)
        grants = [g for g in grants if g.get("id") != grant_id]
        if len(grants) == before:
            return False
        self._persist(grants)
        return True

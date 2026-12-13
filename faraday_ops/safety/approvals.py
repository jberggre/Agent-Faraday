"""Unified outward approval cards and revocable per-action/recipient standing grants."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


OUTWARD_CARD_KINDS = frozenset({"send", "post", "sign", "delete", "create_account", "purchase"})

ALLOW_STANDING_ACTIONS = frozenset({"send", "post", "sign"})

NEVER_STANDING_ACTIONS = frozenset({
    "purchase", "payment", "buy", "checkout", "order", "subscribe",
    "create_account", "signup", "register",
    "delete", "remove", "destroy",
    "money_transfer", "transfer", "wire", "bank_transfer", "send_money",
    "live_trading", "trade", "live_trade", "broker_order", "securities_trade",
    "other_account",
})


_DIGEST_FIELDS = (
    "action_kind",
    "recipients",
    "content",
    "summary",
    "item",
    "store",
    "total_with_fees",
    "payment_method",
    "command",
    "cwd",
    "destination",
    "provider",
    "context_ids",
)


def canonical_action_digest(action: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 digest binding an approval card to proposed action fields."""
    raw_rec = action.get("recipients") or []
    rec_list = [str(r) for r in raw_rec] if isinstance(raw_rec, (list, tuple)) else [str(raw_rec)]
    canonical: dict[str, Any] = {
        "action_kind": str(action.get("action_kind") or "").strip().lower(),
        "recipients": rec_list,
        "content": str(action.get("content") or ""),
        "summary": str(action.get("summary") or ""),
    }
    for field in _DIGEST_FIELDS[4:]:
        val = action.get(field)
        if val not in (None, "", [], ()):
            canonical[field] = list(val) if isinstance(val, tuple) else val
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def verify_approval_digest(card: dict[str, Any], proposed: dict[str, Any]) -> bool:
    """Return True only when *card*'s action_digest matches *proposed* fields."""
    stored = str(card.get("action_digest") or "")
    if not stored:
        return False
    return hmac.compare_digest(stored, canonical_action_digest(proposed))


def can_offer_dont_ask_again(action_kind: str, recipients: list[str] | tuple[str, ...] | None = None) -> bool:
    """Return True ONLY when *action_kind* is explicitly allowlisted for standing grants (fail closed)."""
    kind = action_kind.strip().lower()
    if not kind or kind in NEVER_STANDING_ACTIONS or kind not in ALLOW_STANDING_ACTIONS:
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

    card["action_digest"] = canonical_action_digest(card)
    return card


class StandingGrantStore:
    """Persisted store of per-action/recipient standing grants."""

    def __init__(self, path: Path) -> None:
        self.path = path
        if not self.path.exists():
            self._persist([])
        else:
            # Migrate legacy grants (no expires_at) to expired.
            self._migrate_legacy()

    def _migrate_legacy(self) -> None:
        """Treat existing grants without expires_at as already expired."""
        grants = self._load()
        migrated = False
        for g in grants:
            if "expires_at" not in g:
                created = g.get("created_at", datetime.now(timezone.utc).isoformat())
                g["expires_at"] = created  # already expired
                g["remaining_uses"] = 0
                migrated = True
        if migrated:
            self._persist(grants)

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

    def grant(
        self,
        action_kind: str,
        recipient: str,
        *,
        expires_after_seconds: float = 86400.0,
        max_uses: int = 1,
    ) -> dict[str, Any]:
        kind = action_kind.strip().lower()
        rec = recipient.strip().lower()
        if not can_offer_dont_ask_again(kind):
            raise ValueError(f"Cannot grant standing approval for forbidden action kind: {kind}")
        if not rec:
            raise ValueError("Recipient must be non-empty")

        grants = self._load()
        now = datetime.now(timezone.utc)
        record: dict[str, Any] = {
            "id": f"sg-{uuid.uuid4().hex[:12]}",
            "action_kind": kind,
            "recipient": rec,
            "created_at": now.isoformat(),
            "expires_at": (now + timedelta(seconds=expires_after_seconds)).isoformat(),
            "remaining_uses": max_uses,
        }
        grants.append(record)
        self._persist(grants)
        return record

    def is_granted(
        self,
        action_kind: str,
        recipient: str,
        *,
        content: str = "",
    ) -> bool:
        kind = action_kind.strip().lower()
        rec = recipient.strip().lower()
        if not can_offer_dont_ask_again(kind):
            return False
        grants = self._load()
        now = datetime.now(timezone.utc)
        for g in grants:
            if g.get("action_kind") == kind and g.get("recipient") == rec:
                # Check expiry
                expires_at_str = g.get("expires_at")
                if expires_at_str:
                    try:
                        expires_at = datetime.fromisoformat(expires_at_str)
                        if now >= expires_at:
                            return False
                    except (ValueError, TypeError):
                        pass  # bad date, treat as expired
                # Check remaining uses
                remaining = g.get("remaining_uses", 0)
                if remaining <= 0:
                    return False
                # Decrement and persist
                g["remaining_uses"] = remaining - 1
                self._persist(grants)
                # Re-scan content if provided
                if content:
                    from faraday_ops.safety.outbound_guard import scan_outbound
                    result = scan_outbound(content, channel="outbound", explicit_sensitive_ok=True)
                    if result.blocked:
                        return False
                return True
        return False

    def list_grants(self) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        grants = self._load()
        result = []
        for g in grants:
            if not can_offer_dont_ask_again(g.get("action_kind", "")):
                continue
            # Skip expired
            expires_at_str = g.get("expires_at")
            if expires_at_str:
                try:
                    expires_at = datetime.fromisoformat(expires_at_str)
                    if now >= expires_at:
                        continue
                except (ValueError, TypeError):
                    continue
            # Compute age
            created_at_str = g.get("created_at", "")
            age_seconds: float = 0.0
            if created_at_str:
                try:
                    created_at = datetime.fromisoformat(created_at_str)
                    age_seconds = (now - created_at).total_seconds()
                except (ValueError, TypeError):
                    pass
            entry = dict(g)
            entry["age_seconds"] = age_seconds
            result.append(entry)
        return result

    def revoke(self, grant_id: str) -> bool:
        grants = self._load()
        before = len(grants)
        grants = [g for g in grants if g.get("id") != grant_id]
        if len(grants) == before:
            return False
        self._persist(grants)
        return True


class OutwardApprovalQueue:
    """Thread-safe outward approval card queue backed by a JSON file (mode 0600)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (json.JSONDecodeError, FileNotFoundError):
            return []

    def _persist(self, cards: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        closed = False
        try:
            os.write(fd, json.dumps(cards, indent=2).encode("utf-8"))
            os.fsync(fd)
            os.close(fd)
            closed = True
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.path)
        except Exception:
            if not closed:
                os.close(fd)
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def enqueue(self, card: dict[str, Any]) -> dict[str, Any]:
        """Normalize and store a pending outward approval card."""
        item = dict(card)
        card_id = str(item.get("id") or item.get("card_id") or f"ap-{uuid.uuid4().hex[:12]}")
        item["id"] = card_id
        item["card_id"] = card_id
        item["status"] = "pending"
        item["allow_dont_ask_again"] = can_offer_dont_ask_again(
            str(item.get("action_kind") or ""), item.get("recipients")
        )
        item["action_digest"] = canonical_action_digest(item)
        with self._lock:
            cards = self._load()
            existing_ids = {c.get("id") or c.get("card_id") for c in cards}
            if card_id not in existing_ids:
                cards.append(item)
            self._persist(cards)
        return dict(item)

    def list_pending(self) -> list[dict[str, Any]]:
        """Return copies of pending cards with recomputed allow_dont_ask_again."""
        with self._lock:
            cards = self._load()
        result = []
        for c in cards:
            if c.get("status") == "pending":
                rec = dict(c)
                rec["allow_dont_ask_again"] = can_offer_dont_ask_again(
                    str(rec.get("action_kind") or ""), rec.get("recipients")
                )
                result.append(rec)
        return result

    def decide(
        self,
        card_id: str,
        decision: str,
        *,
        standing_store: StandingGrantStore | None = None,
        grant_standing: bool = False,
        expected_digest: str | None = None,
    ) -> dict[str, Any]:
        """Approve or deny a pending outward approval card (single-use)."""
        if decision not in ("approve", "deny"):
            return {"ok": False, "error": "invalid_decision"}
        with self._lock:
            cards = self._load()
            idx = None
            for i, c in enumerate(cards):
                if (c.get("id") or c.get("card_id")) == card_id and c.get("status") == "pending":
                    idx = i
                    break
            if idx is None:
                return {"ok": False, "error": "unknown_card"}

            card = cards[idx]
            if expected_digest is not None:
                stored_digest = str(card.get("action_digest") or "")
                if not stored_digest or not hmac.compare_digest(stored_digest, str(expected_digest)):
                    return {"ok": False, "error": "digest_mismatch"}
            action_kind = str(card.get("action_kind") or "")
            recipients = card.get("recipients") or []
            card["status"] = "approved" if decision == "approve" else "denied"
            self._persist(cards)

        standing_granted = False
        if (
            decision == "approve"
            and grant_standing
            and standing_store is not None
            and can_offer_dont_ask_again(action_kind, recipients)
        ):
            for rec in recipients:
                try:
                    standing_store.grant(action_kind, rec)
                except ValueError:
                    return {
                        "ok": True,
                        "card_id": card_id,
                        "decision": decision,
                        "title": card.get("summary") or action_kind or "Approval",
                        "standing_granted": False,
                    }
            standing_granted = bool(recipients)

        return {
            "ok": True,
            "card_id": card_id,
            "decision": decision,
            "title": card.get("summary") or action_kind or "Approval",
            "standing_granted": standing_granted,
        }

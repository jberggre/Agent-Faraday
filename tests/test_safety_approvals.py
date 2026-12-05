"""D4: Unified outward approval cards and revocable per-action/recipient standing grants."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from faraday_ops.safety.approvals import (
    NEVER_STANDING_ACTIONS,
    StandingGrantStore,
    build_approval_card,
    can_offer_dont_ask_again,
)


def test_unified_approval_card_format_covers_all_outward_kinds():
    for kind in ("send", "post", "sign", "delete", "create_account"):
        card = build_approval_card(
            action_kind=kind,
            recipients=["alice@example.com"],
            content="Full message body here",
            summary=f"Perform {kind}",
        )
        assert card["action_kind"] == kind
        assert card["recipients"] == ["alice@example.com"]
        assert card["content"] == "Full message body here"
        assert "allow_dont_ask_again" in card
        if kind in {"delete", "create_account"}:
            assert card["allow_dont_ask_again"] is False
        else:
            assert card["allow_dont_ask_again"] is True

    # Purchase card includes item, store, total_with_fees, payment_method and NEVER allows standing grant.
    purchase = build_approval_card(
        action_kind="purchase",
        recipients=["store@example.com"],
        content="Order USB-C cable",
        item="USB-C cable",
        store="Hardware Store",
        total_with_fees="$24.99",
        payment_method="One-time virtual card",
    )
    assert purchase["action_kind"] == "purchase"
    assert purchase["item"] == "USB-C cable"
    assert purchase["store"] == "Hardware Store"
    assert purchase["total_with_fees"] == "$24.99"
    assert purchase["payment_method"] == "One-time virtual card"
    assert purchase["allow_dont_ask_again"] is False


def test_standing_grants_never_offered_or_honored_for_forbidden_actions(tmp_path: Path):
    store = StandingGrantStore(tmp_path / "standing_grants.json")
    for kind in ("purchase", "payment", "create_account", "delete", "money_transfer", "live_trading", "other_account"):
        assert kind in NEVER_STANDING_ACTIONS
        assert can_offer_dont_ask_again(kind) is False
        with pytest.raises(ValueError):
            store.grant(kind, "anyone@example.com")

    # Tampered file on disk must still never honor forbidden grants.
    (tmp_path / "standing_grants.json").write_text(
        json.dumps([{"id": "bad1", "action_kind": "delete", "recipient": "all"}]),
        encoding="utf-8",
    )
    assert store.is_granted("delete", "all") is False
    assert store.is_granted("purchase", "all") is False


def test_standing_grants_scope_to_action_and_recipient_and_can_be_revoked(tmp_path: Path):
    store = StandingGrantStore(tmp_path / "standing_grants.json")
    rec = store.grant("send", "ALICE@example.com")
    assert rec["id"]
    assert store.is_granted("send", "alice@example.com") is True
    assert store.is_granted("send", "bob@example.com") is False
    assert store.is_granted("post", "alice@example.com") is False

    listed = store.list_grants()
    assert len(listed) == 1
    assert listed[0]["id"] == rec["id"]

    assert store.revoke(rec["id"]) is True
    assert store.is_granted("send", "alice@example.com") is False
    assert store.list_grants() == []

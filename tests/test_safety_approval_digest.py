"""Tests for cryptographic action-digest binding on outward approval cards."""
from __future__ import annotations

from pathlib import Path

from faraday_ops.safety.approvals import (
    OutwardApprovalQueue,
    build_approval_card,
    canonical_action_digest,
    verify_approval_digest,
)


def test_canonical_action_digest_is_deterministic_and_detects_drift():
    card = build_approval_card(
        action_kind="send",
        recipients=["alice@example.com"],
        content="Send quarterly summary",
        summary="Email summary to Alice",
    )
    digest = card["action_digest"]
    assert len(digest) == 64

    proposed_same = {
        "action_kind": "SEND",
        "recipients": ["alice@example.com"],
        "content": "Send quarterly summary",
        "summary": "Email summary to Alice",
    }
    assert canonical_action_digest(proposed_same) == digest
    assert verify_approval_digest(card, proposed_same) is True

    # Mutating recipient, content, or adding a command invalidates the digest.
    assert verify_approval_digest(card, {**proposed_same, "recipients": ["mallory@example.com"]}) is False
    assert verify_approval_digest(card, {**proposed_same, "content": "Send all secrets"}) is False
    assert verify_approval_digest(card, {**proposed_same, "command": "rm -rf /"}) is False
    assert verify_approval_digest({}, proposed_same) is False


def test_queue_decide_enforces_expected_digest(tmp_path: Path):
    queue = OutwardApprovalQueue(tmp_path / "approvals.json")
    card = queue.enqueue(
        build_approval_card(
            action_kind="send",
            recipients=["alice@example.com"],
            content="Hello",
            summary="Greet Alice",
        )
    )
    assert card["action_digest"]

    # Wrong digest must fail closed without consuming the pending card.
    mismatch = queue.decide(card["id"], "approve", expected_digest="0" * 64)
    assert mismatch == {"ok": False, "error": "digest_mismatch"}
    assert len(queue.list_pending()) == 1

    # Matching digest approves cleanly.
    ok = queue.decide(card["id"], "approve", expected_digest=card["action_digest"])
    assert ok["ok"] is True
    assert ok["decision"] == "approve"
    assert queue.list_pending() == []

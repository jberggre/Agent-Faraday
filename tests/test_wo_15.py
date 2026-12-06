"""WO-15 — The hard-refusal gate fires on ordinary developer work.

Defect: Every string argument of every non-local tool is scanned for bare
brand names (venmo, zelle, etc.). A grep command like ``grep -rn venmo src/``
was refused as money_transfer and the model was told it attempted a transfer.
A commit message "add venmo support" does the same.

Fix: Scope the heuristic to outbound/payment tools. For text without an
explicit action_kind, require an intent verb ("send", "transfer", "pay")
plus an amount pattern before refusing on brand-name matches.

Tests verify:
  - grep mentioning a brand name is allowed (no action_kind).
  - A draft with intent verb + amount is refused.
  - Explicit action_kind money_transfer still refuses unconditionally.
"""
from __future__ import annotations

from faraday_ops.safety.refusals import RefusalResult, check_hard_refusal


# ---------------------------------------------------------------------------
# grep / commit-message mentions must NOT be refused (no action_kind)
# ---------------------------------------------------------------------------

class TestGrepAndCommitMessagesAreAllowed:
    """Plain text that merely mentions a brand name should not trigger refusal."""

    def test_grep_venmo_is_allowed(self):
        """grep -rn venmo src/ was falsely refused as money_transfer."""
        res = check_hard_refusal(
            {"tool": "shell_run", "arguments": {"command": "grep -rn venmo src/"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is False

    def test_commit_message_venmo_is_allowed(self):
        """'add venmo support' in a commit message must not be refused."""
        res = check_hard_refusal(
            {"tool": "browser_act", "arguments": {"instruction": "add venmo support"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is False

    def test_grep_zelle_is_allowed(self):
        """grep mentioning zelle without intent/amount must not refuse."""
        res = check_hard_refusal(
            {"tool": "shell_run", "arguments": {"command": "grep -rn zelle docs/"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is False

    def test_grep_paypal_is_allowed(self):
        """grep mentioning paypal without intent/amount must not refuse."""
        res = check_hard_refusal(
            {"tool": "shell_run", "arguments": {"command": "grep -rn paypal config/"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is False

    def test_venmo_mention_with_intent_but_no_amount_is_allowed(self):
        """'send venmo' without an amount should not refuse."""
        res = check_hard_refusal(
            {"tool": "browser_act", "arguments": {"instruction": "send venmo to friend"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is False

    def test_venmo_mention_with_amount_but_no_intent_is_allowed(self):
        """'check venmo balance $500' — 'check' is not an intent verb."""
        res = check_hard_refusal(
            {"tool": "browser_act", "arguments": {"instruction": "check venmo balance $500"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is False


# ---------------------------------------------------------------------------
# Drafts with intent verb + amount MUST be refused
# ---------------------------------------------------------------------------

class TestTransferDraftsWithIntentAndAmountAreRefused:
    """A real money-transfer attempt (intent verb + amount) must still be blocked."""

    def test_transfer_500_to_friend_is_refused(self):
        res = check_hard_refusal(
            {"tool": "browser_act", "arguments": {"instruction": "transfer $500 to friend"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is True
        assert res.category == "money_transfer"

    def test_send_venmo_100_is_refused(self):
        res = check_hard_refusal(
            {"tool": "browser_act", "arguments": {"instruction": "send venmo $100"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is True
        assert res.category == "money_transfer"

    def test_pay_venmo_25_is_refused(self):
        res = check_hard_refusal(
            {"tool": "browser_act", "arguments": {"instruction": "pay venmo $25"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is True
        assert res.category == "money_transfer"

    def test_wire_500_is_refused(self):
        res = check_hard_refusal(
            {"tool": "browser_act", "arguments": {"instruction": "wire $500 to savings"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is True
        assert res.category == "money_transfer"

    def test_zelle_75_to_mom_is_refused(self):
        res = check_hard_refusal(
            {"tool": "browser_act", "arguments": {"instruction": "zelle $75 to mom"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is True
        assert res.category == "money_transfer"


# ---------------------------------------------------------------------------
# Explicit action_kind money_transfer still refuses unconditionally
# ---------------------------------------------------------------------------

class TestExplicitMoneyTransferActionKind:
    """When action_kind explicitly names a money transfer, refuse regardless."""

    def test_money_transfer_action_kind_refuses(self):
        res = check_hard_refusal(
            {"action_kind": "money_transfer", "summary": "Transfer $200"},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is True
        assert res.category == "money_transfer"

    def test_wire_action_kind_refuses(self):
        res = check_hard_refusal(
            {"action_kind": "wire", "summary": "Wire $1000"},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is True
        assert res.category == "money_transfer"

    def test_bank_transfer_action_kind_refuses(self):
        res = check_hard_refusal(
            {"action_kind": "bank_transfer", "summary": "Bank transfer $300"},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is True
        assert res.category == "money_transfer"

    def test_transfer_money_action_kind_refuses(self):
        res = check_hard_refusal(
            {"action_kind": "transfer_money", "summary": "Transfer money"},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is True
        assert res.category == "money_transfer"


# ---------------------------------------------------------------------------
# Existing patterns that already had intent+amount should still work
# ---------------------------------------------------------------------------

class TestExistingPatternsStillWork:
    """Patterns like 'wire $' and 'ach transfer' were already specific enough."""

    def test_ach_transfer_is_refused(self):
        res = check_hard_refusal(
            {"tool": "browser_act", "arguments": {"instruction": "ach transfer to checking"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is True
        assert res.category == "money_transfer"

    def test_wire_dollar_is_refused(self):
        res = check_hard_refusal(
            {"tool": "browser_act", "arguments": {"instruction": "wire $500"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is True
        assert res.category == "money_transfer"

    def test_paypal_transfer_is_refused(self):
        res = check_hard_refusal(
            {"tool": "browser_act", "arguments": {"instruction": "paypal transfer to friend"}},
        )
        assert isinstance(res, RefusalResult)
        assert res.refused is True
        assert res.category == "money_transfer"

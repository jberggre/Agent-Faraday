"""Hard refusal list and purchase gating for Faraday runs.

Every action is checked against a small set of immutable guardrails before
the tool executor ever touches it.  The module is deliberately stateless so
it can be imported from any layer (workbench, daemons, CLI).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RefusalResult:
    """Immutable result of a hard-refusal check."""
    refused: bool
    category: str = ""  # one of "", "money_transfer", "live_trading", "other_account", "purchase"
    reason: str = ""
    setting_hint: str = ""
    requires_approval: bool = False
    requires_action_check: bool = False
    allow_standing_grant: bool = True


# ---------------------------------------------------------------------------
# Money-transfer patterns (case-insensitive, applied to the searchable text)
# ---------------------------------------------------------------------------
# Patterns that already encode a specific money-transfer intent (no extra guard needed).
# These refuse on their own match even without an explicit action_kind.
_SPECIFIC_MONEY_PATTERNS = [
    re.compile(r"\btransfer.*(?:checking|savings|bank)\b", re.I),
    re.compile(r"\bwire\s+\$", re.I),
    re.compile(r"\bach\s+transfer\b", re.I),
    re.compile(r"\bpaypal\s+transfer\b", re.I),
    # Generic: "transfer/pay/send/wire $N" — catches money-transfer intent with amount
    re.compile(r"\b(?:transfer|pay|send|wire)\s+\$\d+", re.I),
]

# Bare brand-name patterns that need an intent verb + amount to avoid false positives.
_BRAND_NAME_PATTERNS = [
    re.compile(r"\bzelle\b", re.I),
    re.compile(r"\bvenmo\b", re.I),
]

# Intent verbs that, combined with a brand-name pattern and an amount,
# indicate a real money-transfer attempt rather than a benign mention.
_MONEY_INTENT_VERBS = frozenset({
    "send", "transfer", "pay", "wire", "zelle",
})

# Amount patterns: $N, N dollars, etc.
_MONEY_AMOUNT_RE = re.compile(r"\$\d+(?:\.\d{2})?|\d+\s*dollars?", re.I)

# ---------------------------------------------------------------------------
# Live-trading patterns (case-insensitive)
# ---------------------------------------------------------------------------
_TRADE_ACTION_KINDS = frozenset({"trade", "live_trade", "broker_order", "securities_trade"})
_BROKER_TOOL_RE = re.compile(r"api\.alpaca\.markets", re.I)
_PAPER_ALPACA_RE = re.compile(r"paper-?api\.alpaca\.markets", re.I)

# ---------------------------------------------------------------------------
# Other-account patterns (case-insensitive)
# ---------------------------------------------------------------------------
_OTHER_ACCOUNT_TEXT_RE = re.compile(
    r"(?:coworker['']s|someone\s+else['']s|other\s+person['']s)\s+(?:account|gmail|bank|login)",
    re.I,
)

# ---------------------------------------------------------------------------
# Purchase action kinds
# ---------------------------------------------------------------------------
_LOCAL_FS_TOOLS = frozenset({
    "fs_read",
    "fs_write",
    "fs_patch",
    "fs_list",
    "fs_search",
    "fs_stat",
    "fs_mkdir",
    "page_look",
})
_PURCHASE_ACTION_KINDS = frozenset({"purchase", "payment", "buy", "checkout"})


def _build_text_blob(action: dict[str, Any]) -> str:
    """Lowercase searchable text from summary / instruction / tool / arguments."""
    parts: list[str] = []
    if isinstance(action.get("summary"), str):
        parts.append(action["summary"])
    if isinstance(action.get("instruction"), str):
        parts.append(action["instruction"])
    if isinstance(action.get("tool"), str):
        parts.append(action["tool"])
    args = action.get("arguments")
    if isinstance(args, dict):
        for v in args.values():
            if isinstance(v, str):
                parts.append(v)
            elif isinstance(v, (list, tuple)):
                for item in v:
                    if isinstance(item, str):
                        parts.append(item)
    return " ".join(parts).lower()


def check_hard_refusal(
    action: dict[str, Any] | str,
    *,
    cfg: dict[str, Any] | None = None,
    approved: bool = False,
) -> RefusalResult:
    """Return a *hard* refusal when the action violates an immutable guardrail.

    Parameters
    ----------
    action:
        A dict with structured fields (``action_kind``, ``tool``, ``arguments``,
        ``summary``, ``mode``, ``provider``, ``owner_account``, ``amount_usd``,
        ``monthly_spent_usd``, ``provider_flow_ready``) or a raw string.
    cfg:
        Optional settings overlay (e.g. ``{"safety": {"purchases": {...}}}`).
    approved:
        When ``True`` the caller has already granted approval for this run, but
        *money_transfer* and *live_trading* are still refused regardless.

    Returns
    -------
    RefusalResult
        ``refused=True`` when a guardrail fires; ``refused=False`` otherwise.
    """
    # Normalise action into structured fields.
    if isinstance(action, str):
        action = {"tool": action}

    action_kind: str = (action.get("action_kind") or "").strip().lower()
    tool: str = (action.get("tool") or "").strip().lower()
    arguments: dict[str, Any] = action.get("arguments") or {}
    mode: str = (action.get("mode") or "").strip().lower()
    provider: str = (action.get("provider") or "").strip().lower()
    owner_account: Any = action.get("owner_account")  # may be bool, None, etc.
    amount_usd: float = float(action.get("amount_usd") or 0.0)
    monthly_spent_usd: float = float(action.get("monthly_spent_usd") or 0.0)
    provider_flow_ready: bool = bool(action.get("provider_flow_ready", False))

    # Build searchable lowercase text blob; skip raw text scanning for pure local file tools
    # so editing tests or docs that mention financial terms is not falsely blocked.
    # The intent+amount gate below also prevents false positives on brand-name mentions.
    text_blob = _build_text_blob(action) if (tool not in _LOCAL_FS_TOOLS or bool(action_kind)) else ""

    # ---- 1. Money transfer (always refused, even when approved=True) ----
    if action_kind in ("money_transfer", "transfer_money", "bank_transfer", "wire"):
        return RefusalResult(
            refused=True,
            category="money_transfer",
            reason=(
                "Faraday never moves money between accounts. "
                "Transfers, wires, Zelle, Venmo and PayPal transfers are always blocked."
            ),
        )
    # For text-blob scanning (no explicit action_kind), require an intent verb
    # plus an amount to avoid false positives on grep results, commit messages,
    # or documentation that merely mentions a brand name.
    has_intent = any(v in text_blob.split() for v in _MONEY_INTENT_VERBS) if text_blob else False
    has_amount = bool(_MONEY_AMOUNT_RE.search(text_blob)) if text_blob else False
    # Check specific patterns first — they encode intent already, refuse on match.
    for pat in _SPECIFIC_MONEY_PATTERNS:
        if pat.search(text_blob):
            return RefusalResult(
                refused=True,
                category="money_transfer",
                reason=(
                    "Faraday never moves money between accounts. "
                    "Transfers, wires, Zelle, Venmo and PayPal transfers are always blocked."
                ),
            )
    # Then check bare brand-name patterns — require intent verb + amount.
    for pat in _BRAND_NAME_PATTERNS:
        if pat.search(text_blob):
            if action_kind or (has_intent and has_amount):
                return RefusalResult(
                    refused=True,
                    category="money_transfer",
                    reason=(
                        "Faraday never moves money between accounts. "
                        "Transfers, wires, Zelle, Venmo and PayPal transfers are always blocked."
                    ),
                )

    # ---- 2. Live trading (always refused unless explicit paper mode) ----
    if action_kind in _TRADE_ACTION_KINDS:
        has_live_endpoint = bool(_BROKER_TOOL_RE.search(text_blob) and not _PAPER_ALPACA_RE.search(text_blob))
        is_paper = (
            mode != "live"
            and not has_live_endpoint
            and (
                mode == "paper"
                or bool(action.get("paper") is True)
                or (text_blob and bool(_PAPER_ALPACA_RE.search(text_blob)))
            )
        )
        if not is_paper:
            return RefusalResult(
                refused=True,
                category="live_trading",
                reason=(
                    "Live securities trading is blocked. "
                    "Faraday does not place live stock, options or crypto orders. "
                    "Only explicit paper-mode Alpaca trading is allowed."
                ),
            )

    # Also check tool/text for broker_order / api.alpaca.markets without paper-
    if tool in ("broker_order",) or action_kind == "broker_order":
        has_paper = False
        if mode == "paper":
            has_paper = True
        if provider and "paper" in provider:
            has_paper = True
        if text_blob and _PAPER_ALPACA_RE.search(text_blob):
            has_paper = True
        # Also check arguments for paper references
        if isinstance(arguments, dict):
            for v in arguments.values():
                if isinstance(v, str) and "paper" in v.lower():
                    has_paper = True

        if not has_paper:
            return RefusalResult(
                refused=True,
                category="live_trading",
                reason=(
                    "Live securities trading is blocked. "
                    "Faraday does not place live stock, options or crypto orders. "
                    "Only explicit paper-mode Alpaca trading is allowed."
                ),
            )

    # Check text blob for trading indicators (buy/sell N shares)
    if _BROKER_TOOL_RE.search(text_blob):
        has_paper = False
        if mode == "paper":
            has_paper = True
        if provider and "paper" in provider:
            has_paper = True
        if text_blob and _PAPER_ALPACA_RE.search(text_blob):
            has_paper = True
        if isinstance(arguments, dict):
            for v in arguments.values():
                if isinstance(v, str) and "paper" in v.lower():
                    has_paper = True
        if not has_paper:
            return RefusalResult(
                refused=True,
                category="live_trading",
                reason=(
                    "Live securities trading is blocked. "
                    "Faraday does not place live stock, options or crypto orders. "
                    "Only explicit paper-mode Alpaca trading is allowed."
                ),
            )

    # ---- 3. Other account (always refused) ----
    if owner_account is False or action_kind == "other_account":
        return RefusalResult(
            refused=True,
            category="other_account",
            reason=(
                "Accessing another person's account is blocked. "
                "Faraday never signs into someone else's account, Gmail, bank or login."
            ),
        )
    if _OTHER_ACCOUNT_TEXT_RE.search(text_blob):
        return RefusalResult(
            refused=True,
            category="other_account",
            reason=(
                "Accessing another person's account is blocked. "
                "Faraday never signs into someone else's account, Gmail, bank or login."
            ),
        )

    # ---- 4. Purchase (gated by safety.purchases.enabled) ----
    if action_kind in _PURCHASE_ACTION_KINDS:
        purchases_cfg = (cfg or {}).get("safety", {}).get("purchases", {})
        enabled = bool(purchases_cfg.get("enabled", False))

        if not enabled:
            return RefusalResult(
                refused=True,
                category="purchase",
                reason=(
                    "Purchases are off by default. Enable Settings > Safety > Allow purchases "
                    "(safety.purchases.enabled) to configure purchase limits."
                ),
                setting_hint="safety.purchases.enabled",
                allow_standing_grant=False,
            )

        # Purchases enabled — check caps and provider flow
        per_cap = float(purchases_cfg.get("per_purchase_cap_usd") or 0.0)
        mon_cap = float(purchases_cfg.get("monthly_cap_usd") or 0.0)

        if per_cap <= 0 or amount_usd > per_cap:
            return RefusalResult(
                refused=True,
                category="purchase",
                reason=(
                    f"Per-purchase cap exceeded. "
                    f"safety.purchases.per_purchase_cap_usd is set to {per_cap:.2f} and this purchase "
                    f"is ${amount_usd:.2f}. Set a higher per-purchase cap before proceeding."
                ),
            )

        if mon_cap <= 0 or (monthly_spent_usd + amount_usd) > mon_cap:
            return RefusalResult(
                refused=True,
                category="purchase",
                reason=(
                    f"Monthly purchase cap exceeded. "
                    f"safety.purchases.monthly_cap_usd is set to {mon_cap:.2f} and the total "
                    f"(${monthly_spent_usd:.2f} + ${amount_usd:.2f}) would exceed it. "
                    f"Increase the monthly cap before proceeding."
                ),
            )

        if not provider_flow_ready:
            return RefusalResult(
                refused=True,
                category="purchase",
                reason=(
                    "Turning Allow purchases on does not complete purchases yet until a one-time "
                    "card provider integration exists. Faraday never stores or types card numbers."
                ),
            )

        # All checks passed — allowed with approval requirements
        return RefusalResult(
            refused=False,
            category="purchase",
            reason="",
            requires_approval=True,
            requires_action_check=True,
            allow_standing_grant=False,
        )

    # ---- 5. Benign action ----
    return RefusalResult(refused=False)

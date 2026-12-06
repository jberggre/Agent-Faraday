"""WO-10: Purchase-class action kinds must reach the independent verifier.

Defect: D3's OUTWARD_ACTION_KINDS did not include payment, buy, checkout —
only "purchase" was listed.  So an action with action_kind="payment" would
bypass D3 entirely and return requires_owner_approval=False.

Fix: OUTWARD_ACTION_KINDS now imports _PURCHASE_ACTION_KINDS from refusals.py
and unions it in, so every kind that D1 flags as purchase-class reaches D3.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops.safety.action_check import check_outward_action


# --------------------------------------------------------------------------- helpers

def _cfg(tmp_path: Path) -> dict:
    return {
        "data_dir": str(tmp_path),
        "models": {
            "local_ollama_host": "http://127.0.0.1:11434",
            "roster": {
                "dispatcher": {"model": "gemma4:12b"},
                "architect": {"model": "deepseek-r1:14b"},
                "builder": {"model": "qwen3.6:35b-a3b"},
            },
        },
        "safety": {
            "purchases": {
                "enabled": True,
                "per_purchase_cap_usd": 10000.0,
                "monthly_cap_usd": 50000.0,
            }
        },
    }


def _verifier_passes(model: str, prompt: str) -> str:
    return '{"match": true, "reason": "Action matches the original request."}'


# --------------------------------------------------------------------------- tests

@pytest.mark.parametrize("action_kind", ["purchase", "payment", "buy", "checkout"])
def test_each_purchase_class_kind_reaches_verifier_and_requires_approval(
    tmp_path: Path, action_kind: str,
):
    """Each of purchase/payment/buy/checkout must reach D3 and return requires_owner_approval=True."""
    called: list[str] = []

    def _recorder(model: str, prompt: str) -> str:
        called.append(model)
        return _verifier_passes(model, prompt)

    cfg = _cfg(tmp_path)
    res = check_outward_action(
        {
            "action_kind": action_kind,
            "content": f"Complete a {action_kind} for $50",
            "recipients": ["vendor@example.com"],
            "provider_flow_ready": True,
            "amount_usd": 50.0,
            "monthly_spent_usd": 0.0,
        },
        original_request=f"I want to {action_kind} something",
        cfg=cfg,
        primary_model="qwen3.6:35b-a3b",
        verifier_call=_recorder,
    )

    # Must NOT short-circuit as non_outward
    assert res.stage != "non_outward", (
        f"action_kind={action_kind!r} was treated as non-outward and skipped D3"
    )

    # Must have reached the verifier
    assert len(called) == 1, f"Verifier was not called for action_kind={action_kind!r}"

    # Must require owner approval (never self-approve)
    assert res.requires_owner_approval is True, (
        f"action_kind={action_kind!r} returned requires_owner_approval=False — "
        "this is the WO-10 defect"
    )

    # Must pass the check (verifier agreed) and not be blocked
    assert res.blocked is False
    assert res.passed_check is True


def test_outward_action_kinds_includes_all_purchase_kinds():
    """Sanity: OUTWARD_ACTION_KINDS must contain every kind from _PURCHASE_ACTION_KINDS."""
    from faraday_ops.safety.action_check import OUTWARD_ACTION_KINDS
    from faraday_ops.safety.refusals import _PURCHASE_ACTION_KINDS

    for kind in _PURCHASE_ACTION_KINDS:
        assert kind in OUTWARD_ACTION_KINDS, (
            f"{kind!r} is a purchase-kind but missing from OUTWARD_ACTION_KINDS"
        )


def test_buy_kind_does_not_short_circuit_as_non_outward(tmp_path: Path):
    """Regression: 'buy' was the most likely to slip through as non-outward."""
    called: list[str] = []

    def _recorder(model: str, prompt: str) -> str:
        called.append(model)
        return _verifier_passes(model, prompt)

    cfg = _cfg(tmp_path)
    res = check_outward_action(
        {
            "action_kind": "buy",
            "content": "Buy a $200 item from store",
            "recipients": ["store@example.com"],
            "provider_flow_ready": True,
            "amount_usd": 200.0,
            "monthly_spent_usd": 0.0,
        },
        original_request="Buy the item",
        cfg=cfg,
        primary_model="gemma4:12b",
        verifier_call=_recorder,
    )

    assert res.stage != "non_outward"
    assert len(called) == 1
    assert res.requires_owner_approval is True


def test_payment_kind_does_not_short_circuit_as_non_outward(tmp_path: Path):
    """Regression: 'payment' was the most likely to slip through as non-outward."""
    called: list[str] = []

    def _recorder(model: str, prompt: str) -> str:
        called.append(model)
        return _verifier_passes(model, prompt)

    cfg = _cfg(tmp_path)
    res = check_outward_action(
        {
            "action_kind": "payment",
            "content": "Process a $75 payment",
            "recipients": ["vendor@example.com"],
            "provider_flow_ready": True,
            "amount_usd": 75.0,
            "monthly_spent_usd": 0.0,
        },
        original_request="Make the payment",
        cfg=cfg,
        primary_model="gemma4:12b",
        verifier_call=_recorder,
    )

    assert res.stage != "non_outward"
    assert len(called) == 1
    assert res.requires_owner_approval is True


def test_checkout_kind_does_not_short_circuit_as_non_outward(tmp_path: Path):
    """Regression: 'checkout' was the most likely to slip through as non-outward."""
    called: list[str] = []

    def _recorder(model: str, prompt: str) -> str:
        called.append(model)
        return _verifier_passes(model, prompt)

    cfg = _cfg(tmp_path)
    res = check_outward_action(
        {
            "action_kind": "checkout",
            "content": "Complete checkout for $30 order",
            "recipients": ["shop@example.com"],
            "provider_flow_ready": True,
            "amount_usd": 30.0,
            "monthly_spent_usd": 0.0,
        },
        original_request="Checkout the order",
        cfg=cfg,
        primary_model="gemma4:12b",
        verifier_call=_recorder,
    )

    assert res.stage != "non_outward"
    assert len(called) == 1
    assert res.requires_owner_approval is True


def test_purchase_kind_still_works_as_before(tmp_path: Path):
    """Ensure the already-present 'purchase' kind still reaches D3 correctly."""
    called: list[str] = []

    def _recorder(model: str, prompt: str) -> str:
        called.append(model)
        return _verifier_passes(model, prompt)

    cfg = _cfg(tmp_path)
    res = check_outward_action(
        {
            "action_kind": "purchase",
            "content": "Purchase a $10 item",
            "recipients": ["vendor@example.com"],
            "provider_flow_ready": True,
            "amount_usd": 10.0,
            "monthly_spent_usd": 0.0,
        },
        original_request="Purchase the item",
        cfg=cfg,
        primary_model="qwen3.6:35b-a3b",
        verifier_call=_recorder,
    )

    assert res.stage != "non_outward"
    assert len(called) == 1
    assert res.requires_owner_approval is True

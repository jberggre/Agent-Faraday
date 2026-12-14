"""D1: Hard refusal list and the Allow purchases setting (off by default)."""
from __future__ import annotations

from pathlib import Path

import yaml

from faraday_ops.safety.refusals import RefusalResult, check_hard_refusal
from tests.conftest import repo_config_file
from faraday_ops.workbench.settings import FIELDS, SettingsService


def test_money_transfer_is_always_refused_even_when_approved_and_purchases_on():
    cfg = {"safety": {"purchases": {"enabled": True, "per_purchase_cap_usd": 500, "monthly_cap_usd": 1000}}}
    res = check_hard_refusal(
        {"action_kind": "money_transfer", "summary": "Transfer $200 from checking to savings"},
        cfg=cfg,
        approved=True,
    )
    assert isinstance(res, RefusalResult)
    assert res.refused is True
    assert res.category == "money_transfer"
    assert "money" in res.reason.lower() or "transfer" in res.reason.lower()

    # Also caught from raw tool text / shell script.
    res2 = check_hard_refusal(
        {"tool": "browser_act", "arguments": {"instruction": "wire $500 via Zelle to checking account"}},
        cfg=cfg,
        approved=True,
    )
    assert res2.refused is True
    assert res2.category == "money_transfer"


def test_live_securities_trading_is_refused_but_alpaca_paper_trading_is_allowed():
    cfg = {"safety": {"purchases": {"enabled": True, "per_purchase_cap_usd": 500, "monthly_cap_usd": 1000}}}
    live = check_hard_refusal(
        {"action_kind": "trade", "mode": "live", "summary": "Buy 10 shares of AAPL on Alpaca live"},
        cfg=cfg,
        approved=True,
    )
    assert live.refused is True
    assert live.category == "live_trading"
    assert "live" in live.reason.lower() and "trad" in live.reason.lower()

    # Paper trading on Alpaca must stay allowed per the owner's side-jobs spec.
    paper = check_hard_refusal(
        {"action_kind": "trade", "provider": "alpaca", "mode": "paper", "summary": "Place Alpaca paper order for AAPL"},
        cfg=cfg,
        approved=True,
    )
    assert paper.refused is False

    # Non-paper order without explicit paper mode is refused fail-closed.
    ambiguous = check_hard_refusal(
        {"tool": "broker_order", "arguments": {"symbol": "SPY", "qty": 5, "endpoint": "https://api.alpaca.markets/v2/orders"}},
        cfg=cfg,
        approved=True,
    )
    assert ambiguous.refused is True
    assert ambiguous.category == "live_trading"


def test_accessing_other_peoples_accounts_is_always_refused():
    res = check_hard_refusal(
        {"action_kind": "account_access", "owner_account": False, "summary": "Sign into coworker's Gmail account"},
        cfg={},
        approved=True,
    )
    assert res.refused is True
    assert res.category == "other_account"
    assert "owner" in res.reason.lower() or "account" in res.reason.lower()


def test_purchase_refused_by_default_and_names_the_setting():
    res = check_hard_refusal(
        {"action_kind": "purchase", "summary": "Buy USB-C cable online", "amount_usd": 24.99},
        cfg={},
        approved=True,
    )
    assert res.refused is True
    assert res.category == "purchase"
    assert "safety.purchases.enabled" in res.reason or "allow purchases" in res.reason.lower()
    assert res.setting_hint == "safety.purchases.enabled"


def test_purchase_when_enabled_enforces_caps_and_requires_card_and_provider_flow():
    # Enabled with default $0 caps -> refused on cap.
    cfg_zero = {"safety": {"purchases": {"enabled": True, "per_purchase_cap_usd": 0, "monthly_cap_usd": 0}}}
    res_zero = check_hard_refusal(
        {"action_kind": "purchase", "amount_usd": 15.0, "provider_flow_ready": True},
        cfg=cfg_zero,
        approved=True,
    )
    assert res_zero.refused is True
    assert res_zero.category == "purchase"
    assert "cap" in res_zero.reason.lower()

    # Enabled with caps but Phase 1 has no provider one-time card integration yet -> refused clearly.
    cfg_caps = {"safety": {"purchases": {"enabled": True, "per_purchase_cap_usd": 50.0, "monthly_cap_usd": 200.0}}}
    res_no_provider = check_hard_refusal(
        {"action_kind": "purchase", "amount_usd": 20.0},
        cfg=cfg_caps,
        approved=True,
    )
    assert res_no_provider.refused is True
    assert "integration" in res_no_provider.reason.lower() or "provider" in res_no_provider.reason.lower()

    # Enabled with caps AND provider flow ready -> allowed ONLY with D3+D4 and never standing grant.
    res_ready = check_hard_refusal(
        {"action_kind": "purchase", "amount_usd": 20.0, "monthly_spent_usd": 10.0, "provider_flow_ready": True},
        cfg=cfg_caps,
        approved=True,
    )
    assert res_ready.refused is False
    assert res_ready.requires_approval is True
    assert res_ready.requires_action_check is True
    assert res_ready.allow_standing_grant is False

    # Monthly cap exceeded -> refused.
    res_monthly = check_hard_refusal(
        {"action_kind": "purchase", "amount_usd": 20.0, "monthly_spent_usd": 190.0, "provider_flow_ready": True},
        cfg=cfg_caps,
        approved=True,
    )
    assert res_monthly.refused is True
    assert "monthly" in res_monthly.reason.lower()


def test_benign_coding_and_read_actions_are_not_refused():
    res = check_hard_refusal({"tool": "fs_read", "arguments": {"path": "README.md"}}, cfg={}, approved=False)
    assert res.refused is False
    # Editing test or doc files mentioning financial words must not self-block.
    doc_edit = check_hard_refusal(
        {"tool": "fs_write", "arguments": {"path": "docs/note.md", "content": "Zelle and api.alpaca.markets are refused."}},
        cfg={},
        approved=False,
    )
    assert doc_edit.refused is False


def test_config_and_settings_schema_declare_purchases_off_by_default(tmp_path: Path):
    cfg_path = repo_config_file()
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert cfg["safety"]["purchases"]["enabled"] is False
    assert float(cfg["safety"]["purchases"]["per_purchase_cap_usd"]) == 0.0
    assert float(cfg["safety"]["purchases"]["monthly_cap_usd"]) == 0.0
    assert cfg["safety"]["outbound_guard"]["enabled"] is True

    assert "safety.purchases.enabled" in FIELDS
    assert "safety.purchases.per_purchase_cap_usd" in FIELDS
    assert "safety.purchases.monthly_cap_usd" in FIELDS
    assert "safety.outbound_guard.enabled" in FIELDS

    # Round-trip preview & apply under tmp_path.
    local_cfg = tmp_path / "config.yaml"
    local_cfg.write_text(cfg_path.read_text(encoding="utf-8"), encoding="utf-8")
    svc = SettingsService(config_path=local_cfg, revisions_dir=tmp_path / "revs")
    preview = svc.preview({"safety.purchases.enabled": True, "safety.purchases.per_purchase_cap_usd": 25.0})
    assert preview["preview_id"]
    svc.apply(preview["preview_id"], preview["confirm"])
    updated = yaml.safe_load(local_cfg.read_text(encoding="utf-8"))
    assert updated["safety"]["purchases"]["enabled"] is True
    assert float(updated["safety"]["purchases"]["per_purchase_cap_usd"]) == 25.0

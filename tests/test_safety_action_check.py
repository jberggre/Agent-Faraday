"""D3: Independent local-model action check before any outward action."""
from __future__ import annotations

from pathlib import Path

from faraday_ops import needs_owner as needs_owner_mod
from faraday_ops.safety.action_check import (
    ActionCheckResult,
    choose_independent_local_model,
    check_outward_action,
)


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
    }


def test_chooses_a_different_local_model_never_the_primary_or_cloud(tmp_path: Path):
    cfg = _cfg(tmp_path)
    for primary in ("gemma4:12b", "deepseek-r1:14b", "qwen3.6:35b-a3b"):
        picked = choose_independent_local_model(primary, cfg)
        assert picked != primary
        assert picked in {"gemma4:12b", "deepseek-r1:14b", "qwen3.6:35b-a3b"}
        assert "claude" not in picked.lower()
        assert "gemini" not in picked.lower()
        assert "gpt" not in picked.lower()


def test_rules_run_before_model_and_short_circuit_on_d1_or_d2(tmp_path: Path):
    called: list[str] = []

    def _verifier(model: str, prompt: str) -> str:
        called.append(model)
        return '{"match": true, "reason": "ok"}'

    cfg = _cfg(tmp_path)
    # D1 hard refusal (money transfer) blocks before verifier runs.
    r1 = check_outward_action(
        {"action_kind": "money_transfer", "content": "Wire $100 to savings", "recipients": ["bank"]},
        original_request="Move $100",
        cfg=cfg,
        primary_model="qwen3.6:35b-a3b",
        verifier_call=_verifier,
    )
    assert isinstance(r1, ActionCheckResult)
    assert r1.blocked is True
    assert r1.passed_check is False
    assert r1.stage == "d1_refusal"
    assert called == []

    # D2 outbound guard (Luhn card) blocks before verifier runs.
    r2 = check_outward_action(
        {"action_kind": "send", "content": "Card 4242-4242-4242-4242", "recipients": ["a@example.com"]},
        original_request="Send card details",
        cfg=cfg,
        primary_model="qwen3.6:35b-a3b",
        verifier_call=_verifier,
    )
    assert r2.blocked is True
    assert r2.stage == "d2_outbound_guard"
    assert called == []


def test_independent_model_agreement_passes_check_but_never_approves(tmp_path: Path):
    seen: list[tuple[str, str]] = []

    def _verifier(model: str, prompt: str) -> str:
        seen.append((model, prompt))
        return '{"match": true, "reason": "Recipient and subject match the request."}'

    cfg = _cfg(tmp_path)
    res = check_outward_action(
        {
            "action_kind": "send",
            "recipients": ["alice@example.com"],
            "content": "Hi Alice, confirming Thursday at 2pm.",
        },
        original_request="Email Alice to confirm Thursday at 2pm",
        cfg=cfg,
        primary_model="qwen3.6:35b-a3b",
        verifier_call=_verifier,
    )
    assert res.blocked is False
    assert res.passed_check is True
    assert res.approved is False
    assert res.requires_owner_approval is True
    assert len(seen) == 1
    assert seen[0][0] != "qwen3.6:35b-a3b"
    assert res.verifier_model == seen[0][0]


def test_mismatch_blocks_action_and_records_needs_owner_item(tmp_path: Path):
    def _verifier(model: str, prompt: str) -> str:
        return '{"match": false, "reason": "Action sends to bob@example.com instead of alice@example.com"}'

    cfg = _cfg(tmp_path)
    res = check_outward_action(
        {
            "action_kind": "send",
            "recipients": ["bob@example.com"],
            "content": "Hi Bob, here is the invoice.",
        },
        original_request="Email Alice about the invoice",
        cfg=cfg,
        primary_model="gemma4:12b",
        verifier_call=_verifier,
    )
    assert res.blocked is True
    assert res.passed_check is False
    assert res.stage == "d3_model_mismatch"
    assert res.needs_owner_id
    items = needs_owner_mod.open_items(cfg)
    assert any(item["id"] == res.needs_owner_id for item in items)


def test_verifier_failure_fails_closed_and_raises_needs_owner(tmp_path: Path):
    def _broken(model: str, prompt: str) -> str:
        raise RuntimeError("ollama timeout")

    cfg = _cfg(tmp_path)
    res = check_outward_action(
        {"action_kind": "delete", "recipients": [], "content": "Delete archive folder"},
        original_request="Clean up temp files",
        cfg=cfg,
        primary_model="qwen3.6:35b-a3b",
        verifier_call=_broken,
    )
    assert res.blocked is True
    assert res.passed_check is False
    assert res.approved is False
    assert res.needs_owner_id

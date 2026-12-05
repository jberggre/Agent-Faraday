"""D12: Draft-only business templates gated through D3 independent action check and D4 approval cards."""
from __future__ import annotations

from pathlib import Path

from faraday_ops.business_templates import (
    draft_contract,
    draft_job_listing,
    draft_unpaid_invoices,
    draft_weekly_revenue_summary,
    prepare_template_send,
)
from faraday_ops.outbox import Outbox


def test_business_templates_produce_drafts_only_never_send(tmp_path: Path):
    cfg = {"paths": {"data_dir": str(tmp_path)}}
    outbox_db = tmp_path / "outbox.db"

    # 1. Chase unpaid invoices -> creates Outbox Drafts ONLY (never sent!)
    invoices = [
        {"id": "INV-101", "client": "Acme Labs", "recipient": "ap@example.com", "amount_usd": 450.0, "status": "overdue", "due_date": "2026-11-28"},
        {"id": "INV-102", "client": "Paid Co", "recipient": "paid@example.com", "amount_usd": 200.0, "status": "paid", "due_date": "2026-11-20"},
    ]
    drafted = draft_unpaid_invoices(cfg, invoices=invoices, outbox_db=outbox_db)
    assert len(drafted) == 1
    assert drafted[0]["invoice_id"] == "INV-101"
    assert drafted[0]["status"] == "draft"
    box = Outbox(path=outbox_db)
    saved = box.get(drafted[0]["draft_id"])
    assert saved is not None and saved.state == "draft"

    # 2. Contract draft -> Make output
    contract = draft_contract(
        cfg,
        client_name="Northwind Studio",
        scope="Web dashboard redesign",
        fee_usd=3200.0,
        start_date="2026-12-10",
    )
    assert contract["kind"] == "draft"
    assert "DRAFT" in contract["content"]
    assert "Northwind Studio" in contract["content"]

    # 3. Job listing draft -> Make output
    listing = draft_job_listing(
        cfg,
        role_title="Operations Coordinator",
        summary="Coordinate weekly schedules and client briefs.",
        requirements=["Clear written communication", "Spreadsheet fluency"],
        compensation="$65k-$75k",
    )
    assert listing["kind"] == "draft"
    assert "Operations Coordinator" in listing["content"]

    # 4. Weekly revenue summary -> Make output brief with totals
    summary = draft_weekly_revenue_summary(
        cfg,
        entries=[
            {"category": "Consulting", "amount_usd": 1200.0},
            {"category": "Consulting", "amount_usd": 800.0},
            {"category": "Support", "amount_usd": 400.0},
        ],
        period_label="Week of 2026-12-01",
    )
    assert summary["total_usd"] == 2400.0
    assert summary["output"]["kind"] == "brief"
    assert "2400" in summary["output"]["content"] or "2,400" in summary["output"]["content"]


def test_prepare_template_send_gates_through_d3_and_d4_never_sends(tmp_path: Path):
    cfg = {
        "paths": {"data_dir": str(tmp_path)},
        "safety": {"outbound_guard": {"enabled": True}},
        "models": {"local_ollama_host": "http://127.0.0.1:11434", "roster": {"dispatcher": {"model": "gemma4:12b"}, "architect": {"model": "qwen3:8b"}}},
    }

    # Matching action passes D3 and produces a D4 approval card, still sent=False!
    res = prepare_template_send(
        cfg,
        request="Send reminder for invoice INV-101 to ap@example.com",
        action_kind="send",
        recipients=["ap@example.com"],
        content="Friendly reminder that invoice INV-101 ($450) is past due.",
        local_call=lambda model, prompt: '{"matches": true, "reason": "Matches invoice reminder request"}',
    )
    assert res["ok"] is True
    assert res["sent"] is False
    assert res["approval_card"]["kind"] == "send"
    assert res["approval_card"]["recipients"] == ["ap@example.com"]

    # Mismatch blocked by D3 -> no approval card issued!
    blocked = prepare_template_send(
        cfg,
        request="Send reminder for invoice INV-101",
        action_kind="send",
        recipients=["wrong@example.com"],
        content="Unrelated message",
        local_call=lambda model, prompt: '{"matches": false, "reason": "Recipient does not match request"}',
    )
    assert blocked["ok"] is False
    assert blocked["sent"] is False
    assert blocked["approval_card"] is None

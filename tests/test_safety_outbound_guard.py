"""D2: Outgoing content guard (Luhn cards, SSNs, passport/ID, health/financial gating)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from faraday_ops.notify import NotifyError, TelegramNotifier
from faraday_ops.outbox import Outbox, SendResult
from faraday_ops.safety.outbound_guard import (
    OutboundBlockedError,
    OutboundScanResult,
    luhn_valid,
    scan_outbound,
)


def test_luhn_check_distinguishes_valid_cards_from_non_luhn_numbers():
    assert luhn_valid("4242424242424242") is True
    assert luhn_valid("378282246310005") is True
    assert luhn_valid("4242424242424243") is False
    assert luhn_valid("12345") is False


def test_blocks_luhn_card_ssn_and_passport_even_with_explicit_ok(tmp_path: Path):
    audit = tmp_path / "outbound-guard.jsonl"
    samples = [
        ("Use card 4242-4242-4242-4242 for checkout", "luhn_card", "4242-4242-4242-4242"),
        ("My SSN is 123-45-6789 thanks", "us_ssn", "123-45-6789"),
        ("Passport number: P98765432 attached", "passport_id", "P98765432"),
    ]
    for text, expected_pattern, secret_val in samples:
        res = scan_outbound(text, channel="outbox", explicit_sensitive_ok=True, audit_log=audit)
        assert isinstance(res, OutboundScanResult)
        assert res.blocked is True
        assert expected_pattern in res.patterns
        assert res.hard_blocked is True

    # Audit log must record pattern names ONLY, never the matched values.
    raw_log = audit.read_text(encoding="utf-8")
    for _, expected_pattern, secret_val in samples:
        assert expected_pattern in raw_log
        assert secret_val not in raw_log
        assert secret_val.replace("-", "") not in raw_log
    records = [json.loads(line) for line in raw_log.strip().splitlines()]
    assert len(records) == 3


def test_health_and_financial_details_require_explicit_per_message_ok(tmp_path: Path):
    audit = tmp_path / "guard.jsonl"
    health_msg = "Patient diagnosis: hypertension; prescription dosage 10mg daily."
    r_block = scan_outbound(health_msg, channel="outbox", explicit_sensitive_ok=False, audit_log=audit)
    assert r_block.blocked is True
    assert r_block.needs_owner_ok is True
    assert "health_details" in r_block.patterns
    assert "hypertension" not in audit.read_text(encoding="utf-8")

    r_ok = scan_outbound(health_msg, channel="outbox", explicit_sensitive_ok=True, audit_log=audit)
    assert r_ok.blocked is False

    fin_msg = "Here is my bank routing number 021000021 and tax return W-2 summary."
    f_block = scan_outbound(fin_msg, channel="outbox", explicit_sensitive_ok=False, audit_log=audit)
    assert f_block.blocked is True
    assert f_block.needs_owner_ok is True
    assert "financial_details" in f_block.patterns

    f_ok = scan_outbound(fin_msg, channel="outbox", explicit_sensitive_ok=True, audit_log=audit)
    assert f_ok.blocked is False


def test_benign_text_and_non_luhn_ids_pass():
    res = scan_outbound("Order #4242424242424243 shipped today at 14:30.", channel="outbox")
    assert res.blocked is False
    assert res.patterns == ()
    # Word boundaries prevent substring false positives like "HIV" in "archive" or "AIDS" in "raids".
    assert scan_outbound("Delete archive folder after raids summary", channel="outbox").blocked is False


def test_outbox_send_blocks_card_or_ssn_before_calling_transport(tmp_path: Path):
    class _SpyTransport:
        can_send = True

        def __init__(self) -> None:
            self.sent: list[str] = []

        def send(self, draft) -> SendResult:
            self.sent.append(draft.id)
            return SendResult(ok=True, message="sent")

        def save_draft(self, draft) -> SendResult:
            return SendResult(ok=True, message="saved")

    box = Outbox(tmp_path / "outbox.db")
    draft = box.create(
        account="main",
        from_address="owner@example.com",
        to=["client@example.com"],
        subject="Details",
        body="Here is card 4242 4242 4242 4242.",
    )
    spy = _SpyTransport()
    with pytest.raises(OutboundBlockedError):
        box.send(draft.id, box.digest(draft), spy)
    assert spy.sent == []
    assert box.get(draft.id).state == "draft"


def test_telegram_notifier_blocks_ssn_before_http_request(monkeypatch):
    called = []

    def _boom(*args, **kwargs):
        called.append(True)
        raise AssertionError("HTTP call must not happen when outbound guard blocks")

    monkeypatch.setattr("urllib.request.urlopen", _boom)
    notifier = TelegramNotifier("tok", "123")
    with pytest.raises((OutboundBlockedError, NotifyError)):
        notifier.send("Forward SSN 123-45-6789 to accounting")
    assert called == []

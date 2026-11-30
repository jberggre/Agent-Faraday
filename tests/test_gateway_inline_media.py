"""Hermetic coverage for Telegram inline decisions and non-text messages."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from faraday_ops import gateway, needs_owner


@pytest.fixture()
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    for name in (
        "FARADAY_TELEGRAM_TOKEN",
        "FARADAY_TELEGRAM_OWNER_IDS",
        "FARADAY_TELEGRAM_OWNER_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    return {
        "daemon": {"telegram": {"owner_ids": [7]}},
        "offload": {"secrets_file": str(tmp_path / "no-secrets.env")},
        "gateway": {"facts": False},
    }


class Replies:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []
        self.marked: list[tuple[int, str, dict[str, Any]]] = []

    def __call__(self, chat_id: int, text: str) -> None:
        self.sent.append((chat_id, text))

    def send_message(
        self, chat_id: int, text: str, *, reply_markup: dict[str, Any]
    ) -> None:
        self.marked.append((chat_id, text, reply_markup))


def _item(cfg: dict[str, Any], title: str = "Approve the refund") -> str:
    result = needs_owner.record(cfg, title=title, detail="order 12", kind="telegram_request")
    return str(result["item"]["id"])


def _callback(item_id: str, decision: str, *, sender: int = 7) -> dict[str, Any]:
    return {
        "id": "callback-1",
        "from": {"id": sender},
        "message": {"message_id": 41, "chat": {"id": 7}},
        "data": f"{decision}:{item_id}",
    }


def test_inline_keyboard_uses_the_expected_callback_data() -> None:
    assert gateway.build_inline_keyboard("no-123") == {
        "inline_keyboard": [
            [
                {"text": "Allow", "callback_data": "allow:no-123"},
                {"text": "Not now", "callback_data": "deny:no-123"},
            ]
        ]
    }


def test_owner_only_request_is_sent_with_inline_buttons(cfg: dict[str, Any]) -> None:
    replies = Replies()
    outcome = gateway.handle_update(
        cfg,
        {
            "update_id": 3,
            "message": {
                "from": {"id": 7},
                "chat": {"id": 7},
                "text": "refund order 12",
            },
        },
        send=replies,
    )

    assert outcome["action"] == "queued"
    assert replies.marked == [
        (7, gateway.QUEUED_REPLY, gateway.build_inline_keyboard(outcome["needs_owner"]))
    ]


@pytest.mark.parametrize(
    ("decision", "expected_action", "expected_text"),
    [
        ("allow", "allowed", "Allowed: Approve the refund"),
        ("deny", "denied", "Not now: Approve the refund"),
    ],
)
def test_callback_records_and_resolves_the_owner_decision(
    cfg: dict[str, Any], decision: str, expected_action: str, expected_text: str
) -> None:
    item_id = _item(cfg)
    replies, answered = Replies(), []
    outcome = gateway.handle_callback_query(
        cfg,
        _callback(item_id, decision),
        send=replies,
        answer_callback=lambda callback_id, text: answered.append((callback_id, text)),
    )

    assert outcome["action"] == expected_action
    assert outcome["decision"] == decision
    assert outcome["acknowledgment"] == expected_text
    assert answered == [("callback-1", expected_text)]
    assert replies.sent == [(7, expected_text)]
    assert needs_owner.open_items(cfg) == []
    state = gateway.load_state(gateway.state_path(cfg))
    assert state["callback_decisions"][0]["decision"] == decision
    assert state["callback_decisions"][0]["needs_owner"] == item_id


def test_callback_from_non_owner_does_not_resolve_item(cfg: dict[str, Any]) -> None:
    item_id = _item(cfg)
    replies, answered = Replies(), []

    outcome = gateway.handle_callback_query(
        cfg,
        _callback(item_id, "allow", sender=99),
        send=replies,
        answer_callback=lambda callback_id, text: answered.append((callback_id, text)),
    )

    assert outcome["action"] == "rejected"
    assert answered == [("callback-1", "Not authorized.")]
    assert replies.sent == [(7, "Not authorized.")]
    assert needs_owner.open_items(cfg)[0]["id"] == item_id


def test_poll_loop_routes_callback_updates_and_acknowledges_them(cfg: dict[str, Any]) -> None:
    item_id = _item(cfg)
    answers: list[tuple[str, str]] = []
    replies = Replies()

    class Transport:
        def get_updates(self, offset: int, *, limit: int = 20, timeout_s: int = 0) -> list[dict[str, Any]]:
            return [{"update_id": 20, "callback_query": _callback(item_id, "allow")}]

    result = gateway.poll_once(
        cfg,
        Transport(),
        send=replies,
        answer_callback=lambda callback_id, text: answers.append((callback_id, text)),
    )

    assert result["accepted"] == 1
    assert result["outcomes"][0]["action"] == "allowed"
    assert answers == [("callback-1", "Allowed: Approve the refund")]


def test_voice_without_faster_whisper_gets_the_clear_fallback(
    cfg: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gateway.importlib.util, "find_spec", lambda _name: None)
    replies = Replies()
    result = gateway.handle_update(
        cfg,
        {
            "update_id": 5,
            "message": {
                "from": {"id": 7},
                "chat": {"id": 7},
                "voice": {"file_id": "voice-file"},
            },
        },
        send=replies,
    )

    assert result["action"] == "voice"
    assert replies.sent == [
        (
            7,
            "Voice transcription requires faster-whisper (not installed on this host yet). "
            "Please send text for now.",
        )
    ]


def test_photo_reply_includes_file_id_and_caption(cfg: dict[str, Any]) -> None:
    replies = Replies()
    result = gateway.handle_update(
        cfg,
        {
            "update_id": 6,
            "message": {
                "from": {"id": 7},
                "chat": {"id": 7},
                "photo": [{"file_id": "small"}, {"file_id": "large"}],
                "caption": "Check this label",
            },
        },
        send=replies,
    )

    assert result["action"] == "photo"
    assert result["file_id"] == "large"
    assert replies.sent == [(7, "Photo received (file_id: large). Caption: Check this label")]

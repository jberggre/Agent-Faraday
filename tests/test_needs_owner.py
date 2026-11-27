"""The durable owner queue: dedupe, close, honest delivery, corrupt lines.

The queue is the watchdog's way to cut in: a rail trip or a blocked handoff must
become one durable decision, not a repeated alert. These tests point the queue at
``tmp_path`` through ``FARADAY_DATA_DIR`` and never touch Telegram.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import needs_owner
from faraday_ops.notify import RecordingNotifier


class DeliveringNotifier:
    delivers = True

    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


@pytest.fixture()
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    return {}


def test_record_deduplicates_only_while_the_item_is_open(cfg: dict):
    first = needs_owner.record(
        cfg,
        title="Approve the quote",
        detail="the measured volume is outside the usual range",
        kind="pricing",
        source="Q-1",
    )

    assert first["ok"] is True
    assert first["duplicate"] is False
    first_item = first["item"]
    assert first_item["status"] == needs_owner.OPEN

    again = needs_owner.record(
        cfg,
        title="Approve the quote",
        detail="a different detail on the same open decision",
        kind="pricing",
        source="Q-1",
    )
    assert again["duplicate"] is True
    assert again["item"]["id"] == first_item["id"]
    assert len(needs_owner.open_items(cfg)) == 1


def test_resolve_closes_it_and_a_later_record_is_new(cfg: dict):
    first = needs_owner.record(cfg, title="Approve the quote", kind="pricing")

    closed = needs_owner.resolve(cfg, first["item"]["id"])

    assert closed["ok"] is True
    assert closed["item"]["status"] == needs_owner.CLOSED
    assert needs_owner.open_items(cfg) == []

    second = needs_owner.record(cfg, title="Approve the quote", kind="pricing")
    assert second["duplicate"] is False
    assert second["item"]["id"] != first["item"]["id"]


def test_a_recorder_never_looks_like_delivery(cfg: dict):
    needs_owner.record(cfg, title="Approve the quote", detail="needs a decision")
    notifier = RecordingNotifier()

    result = needs_owner.notify_pending(cfg, notifier=notifier)

    assert result["ok"] is False
    assert result["sent"] == 0
    assert result["pending"] == 1
    assert "no delivery channel" in result["reason"]
    assert notifier.messages is not None
    assert len(notifier.messages) == 1
    assert "Needs you: Approve the quote" in notifier.messages[0]
    item = needs_owner.open_items(cfg)[0]
    assert item["notified"] is False
    assert "notified_at" not in item


def test_delivered_items_are_marked_and_not_sent_twice(cfg: dict):
    needs_owner.record(cfg, title="Approve the quote", detail="needs a decision")
    notifier = DeliveringNotifier()

    first = needs_owner.notify_pending(cfg, notifier=notifier)

    assert first == {"ok": True, "sent": 1}
    assert len(notifier.messages) == 1
    item = needs_owner.open_items(cfg)[0]
    assert item["notified"] is True
    assert "notified_at" in item

    second = needs_owner.notify_pending(cfg, notifier=notifier)

    assert second == {"ok": True, "sent": 0, "reason": "nothing pending"}
    assert len(notifier.messages) == 1


def test_a_corrupt_line_is_skipped_without_losing_valid_rows(cfg: dict):
    first = needs_owner.record(cfg, title="First decision", kind="blocker")
    path = needs_owner.queue_path(cfg)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("{this is not json\n")

    items = needs_owner.open_items(cfg)
    assert [item["id"] for item in items] == [first["item"]["id"]]

    second = needs_owner.record(cfg, title="Second decision", kind="blocker")
    assert second["duplicate"] is False
    items = needs_owner.open_items(cfg)
    assert {item["id"] for item in items} == {
        first["item"]["id"],
        second["item"]["id"],
    }
    assert "{this is not json" not in path.read_text(encoding="utf-8")


class SideEffectNotifier(DeliveringNotifier):
    """A channel whose send lets another writer touch the queue mid-delivery."""

    def __init__(self, during_send, fail_on: int | None = None) -> None:
        super().__init__()
        self.during_send = during_send
        self.fail_on = fail_on

    def send(self, text: str) -> None:
        if self.fail_on is not None and len(self.messages) == self.fail_on:
            from faraday_ops.notify import NotifyError

            raise NotifyError("network down")
        super().send(text)
        self.during_send(len(self.messages))


def test_an_item_recorded_during_a_send_is_not_erased(cfg: dict):
    needs_owner.record(cfg, title="first")

    def during(count):
        if count == 1:
            needs_owner.record(cfg, title="second, from a sprint child")

    result = needs_owner.notify_pending(cfg, notifier=SideEffectNotifier(during))

    assert result["sent"] == 1
    titles = [item["title"] for item in needs_owner.open_items(cfg)]
    assert titles == ["first", "second, from a sprint child"]


def test_an_item_resolved_during_a_send_stays_closed(cfg: dict):
    item = needs_owner.record(cfg, title="first")["item"]

    def during(count):
        needs_owner.resolve(cfg, item["id"])

    needs_owner.notify_pending(cfg, notifier=SideEffectNotifier(during))

    assert needs_owner.open_items(cfg) == []


def test_items_delivered_before_a_failure_are_marked(cfg: dict):
    needs_owner.record(cfg, title="first")
    needs_owner.record(cfg, title="second")
    notifier = SideEffectNotifier(lambda count: None, fail_on=1)

    result = needs_owner.notify_pending(cfg, notifier=notifier)

    assert result["ok"] is False
    assert result["sent"] == 1
    flags = {item["title"]: item["notified"] for item in needs_owner.open_items(cfg)}
    assert flags == {"first": True, "second": False}


def test_the_queue_write_does_not_use_a_shared_temp_name(cfg: dict):
    path = needs_owner.queue_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.with_name(path.name + ".tmp").mkdir()

    assert needs_owner.record(cfg, title="still recorded")["ok"] is True
    assert [item["title"] for item in needs_owner.open_items(cfg)] == ["still recorded"]

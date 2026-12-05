"""D9: Tasks by message (Telegram/phone starts a long job, supports steering, replies via D6)."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from faraday_ops import daemon as daemon_mod
from faraday_ops.jobs.message_tasks import (
    block_message_task,
    complete_message_task,
    list_message_tasks,
    start_task_from_message,
    steer_task_from_message,
)


class _SpyNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


def test_start_steer_complete_and_block_message_task(tmp_path: Path):
    now = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
    cfg = {
        "paths": {"data_dir": str(tmp_path)},
        "notifications": {"quiet_hours": "", "proactive_pings": {"enabled": True}},
    }
    spy = _SpyNotifier()

    task = start_task_from_message(
        cfg,
        "Draft Q4 client update and check open commitments",
        channel="telegram",
        sender_id="owner-1",
        now=now,
    )
    assert task["id"]
    assert task["status"] == "running"
    assert task["channel"] == "telegram"

    # Steer the running task from the same channel
    steered = steer_task_from_message(
        cfg,
        "Focus on Acme Corp first",
        task_id=task["id"],
        channel="telegram",
        sender_id="owner-1",
        now=now,
    )
    assert len(steered["steering_notes"]) == 1
    assert "Acme Corp" in steered["steering_notes"][0]["text"]

    # Steering from a different sender is refused
    import pytest

    with pytest.raises(PermissionError):
        steer_task_from_message(
            cfg,
            "Hijack",
            task_id=task["id"],
            channel="telegram",
            sender_id="stranger",
            now=now,
        )

    # Complete task -> sends D6 "finished" ping
    done = complete_message_task(
        cfg,
        task["id"],
        summary="Draft ready in Outbox",
        now=now,
        notifier=spy,
    )
    assert done["status"] == "finished"
    assert any("Finished" in m and "Draft ready in Outbox" in m for m in spy.messages)

    # Second task blocked -> sends D6 "blocked" ping
    task2 = start_task_from_message(cfg, "Pull vendor quote", channel="phone", sender_id="phone-1", now=now)
    blocked = block_message_task(cfg, task2["id"], reason="Login required", now=now, notifier=spy)
    assert blocked["status"] == "blocked"
    assert any("Blocked" in m and "Login required" in m for m in spy.messages)
    assert len(list_message_tasks(cfg)) == 2


def test_daemon_handles_task_and_steer_commands(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    now = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
    cfg = {"paths": {"data_dir": str(tmp_path)}, "notifications": {"quiet_hours": ""}}
    spy = _SpyNotifier()

    res1 = daemon_mod.handle_command(
        cfg,
        {"command": "task", "argument": "Prepare weekly brief", "user_id": "owner-1", "update_id": 1},
        now=now,
        notifier=spy,
    )
    assert res1["ok"] is True
    assert res1.get("task_id")

    res2 = daemon_mod.handle_command(
        cfg,
        {"command": "steer", "argument": "Keep it under 10 bullets", "user_id": "owner-1", "update_id": 2},
        now=now,
        notifier=spy,
    )
    assert res2["ok"] is True
    tasks = list_message_tasks(cfg)
    assert len(tasks) == 1
    assert any("10 bullets" in n["text"] for n in tasks[0]["steering_notes"])

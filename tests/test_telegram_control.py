"""Inbound commands: a user id, one application per update, and a spool file."""
from __future__ import annotations

import json

import pytest

from daemons import telegram_control as control
from faraday_ops import config


class FakeTransport:
    def __init__(self, updates):
        self.updates = updates

    def get_updates(self, offset, *, limit=20, timeout_s=0):
        return [update for update in self.updates if int(update["update_id"]) >= offset]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    return tmp_path


def cfg():
    return config.load()


def update(update_id: int, *, user: int = 42, text: str = "/pause 2h"):
    return {
        "update_id": update_id,
        "message": {"message_id": update_id, "from": {"id": user}, "chat": {"id": 7}, "text": text},
    }


def test_parse_command_handles_the_bot_suffix():
    assert control.parse_command("/pause@faraday_ops_bot 2h") == ("pause", "2h")
    assert control.parse_command("/status") == ("status", "")
    assert control.parse_command("hello") == ("", "")


def test_an_allowlisted_command_is_spooled(tmp_path):
    transport = FakeTransport([update(10, text="/pause 2h")])
    result = control.poll(
        cfg(),
        transport,
        allowed={42},
        state_override=tmp_path / "state.json",
        commands_override=tmp_path / "commands.jsonl",
    )
    assert result["accepted"] == 1
    assert result["rejected"] == 0
    record = json.loads((tmp_path / "commands.jsonl").read_text(encoding="utf-8").strip())
    assert record["command"] == "pause"
    assert record["argument"] == "2h"
    assert record["user_id"] == 42
    assert record["update_id"] == 10


def test_a_stranger_is_rejected_before_anything_is_written(tmp_path):
    transport = FakeTransport([update(11, user=999, text="/pause 2h")])
    result = control.poll(
        cfg(),
        transport,
        allowed={42},
        state_override=tmp_path / "state.json",
        commands_override=tmp_path / "commands.jsonl",
    )
    assert result["rejected"] == 1
    assert result["accepted"] == 0
    assert (tmp_path / "commands.jsonl").exists() is False


def test_no_allowlist_rejects_everyone(tmp_path):
    transport = FakeTransport([update(12)])
    result = control.poll(
        cfg(),
        transport,
        allowed=set(),
        state_override=tmp_path / "state.json",
        commands_override=tmp_path / "commands.jsonl",
    )
    assert result["accepted"] == 0
    assert result["rejected"] == 1


def test_a_replayed_update_is_applied_once(tmp_path):
    transport = FakeTransport([update(13)])
    kwargs = {
        "allowed": {42},
        "state_override": tmp_path / "state.json",
        "commands_override": tmp_path / "commands.jsonl",
    }
    first = control.poll(cfg(), transport, **kwargs)
    second = control.poll(cfg(), transport, **kwargs)
    assert first["accepted"] == 1
    assert second["accepted"] == 0
    lines = (tmp_path / "commands.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1


def test_an_unknown_command_is_ignored_not_spooled(tmp_path):
    transport = FakeTransport([update(14, text="/deploy now")])
    result = control.poll(
        cfg(),
        transport,
        allowed={42},
        state_override=tmp_path / "state.json",
        commands_override=tmp_path / "commands.jsonl",
    )
    assert result["ignored"] == 1
    assert (tmp_path / "commands.jsonl").exists() is False


def test_owner_ids_come_from_the_environment_and_config(monkeypatch):
    monkeypatch.setenv(control.OWNER_ENV, "42, 43")
    base = cfg()
    base["daemon"]["telegram"]["owner_ids"] = [44]
    assert control.allowed_ids(base) == {42, 43, 44}


def test_an_append_waits_for_a_claimed_spool_and_lands_in_the_fresh_one(tmp_path):
    import fcntl
    import os
    import threading

    spool = tmp_path / "commands.jsonl"
    processing = tmp_path / "commands.jsonl.processing"
    spool.write_text('{"command": "status"}\n', encoding="utf-8")
    handle = spool.open("a", encoding="utf-8")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)  # the daemon claiming the spool

    writer = threading.Thread(
        target=control.append_command, args=(spool, {"command": "pause", "update_id": 2})
    )
    writer.start()
    writer.join(0.2)
    assert writer.is_alive(), "the append did not wait for the claim"
    os.replace(spool, processing)
    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    handle.close()
    writer.join(5)

    assert '"update_id": 2' not in processing.read_text(encoding="utf-8")
    assert '"update_id": 2' in spool.read_text(encoding="utf-8")

"""A command spool left by a crash never runs a command twice."""
from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime

import pytest

from faraday_ops import config, daemon

MOMENT = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)


def cfg():
    return config.load()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FARADAY_GOALS_FILE", str(tmp_path / "no-goals.md"))
    (tmp_path / "data").mkdir(mode=0o700)
    os.chmod(tmp_path / "data", 0o700)


def spool(*records):
    target = daemon.commands_path(cfg())
    with target.open("a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record) + "\n")


def fake_handler(monkeypatch):
    calls = []
    monkeypatch.setattr(
        daemon,
        "handle_command",
        lambda cfg, record, **kw: calls.append(record) or {"ok": True, "command": record.get("command"), "reply": ""},
    )
    return calls


def test_a_leftover_record_older_than_five_minutes_is_dropped(monkeypatch):
    calls = fake_handler(monkeypatch)
    leftover = daemon.commands_path(cfg()).with_name(daemon.COMMANDS_NAME + ".processing")
    leftover.write_text(json.dumps({"command": "skip", "update_id": 9}) + "\n", encoding="utf-8")
    old = time.time() - 600
    os.utime(leftover, (old, old))
    daemon.consume_commands(cfg(), now=MOMENT)
    assert calls == []
    assert not leftover.exists()


def test_an_update_id_is_never_run_twice(monkeypatch):
    calls = fake_handler(monkeypatch)
    spool({"command": "skip", "update_id": 5})
    daemon.consume_commands(cfg(), now=MOMENT)
    spool({"command": "skip", "update_id": 5})
    daemon.consume_commands(cfg(), now=MOMENT)
    assert len(calls) == 1

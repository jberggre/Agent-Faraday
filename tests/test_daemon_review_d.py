"""Daemon review findings (2026-11-26, area D): pause, spool, cadence, trust."""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta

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
    return tmp_path


def loop(tmp_path, *, iterations=1, now_fn=None, tick=None, record_sample=None, **kwargs):
    return daemon.run_loop(
        cfg(),
        iterations=iterations,
        interval_s=1,
        sleep=lambda seconds: None,
        now_fn=now_fn or (lambda: MOMENT),
        tick=tick or (lambda cfg: {"ok": True}),
        sprint=lambda cfg, state, now=None: {"ran": False},
        record_sample=record_sample or (lambda cfg, now=None: {"ok": True}),
        lock_override=tmp_path / "daemon.lock",
        **kwargs,
    )


def spool(*records):
    target = daemon.commands_path(cfg())
    with target.open("a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record) + "\n")


def clock(*moments):
    values = list(moments)

    def now():
        return values.pop(0) if len(values) > 1 else values[0]

    return now


# D2 ---------------------------------------------------------------------
def test_a_pause_issued_during_a_tick_survives_the_loops_save(tmp_path):
    def tick(cfg):
        assert daemon.pause(cfg, "2h", now=MOMENT)["ok"]
        return {"ok": True}

    loop(tmp_path, tick=tick)

    assert daemon.is_paused(cfg(), daemon.load_state(cfg()), now=MOMENT) is True


def test_a_focus_issued_during_a_tick_survives_the_loops_save(tmp_path):
    def tick(cfg):
        daemon.handle_command(cfg, {"command": "focus", "argument": "cad"}, now=MOMENT)
        return {"ok": True}

    loop(tmp_path, tick=tick)

    assert daemon.load_state(cfg())["focus"] == "cad"


# D3 ---------------------------------------------------------------------
def test_a_command_appended_mid_consume_is_not_lost(monkeypatch):
    spool({"command": "status", "update_id": 1})
    real = daemon.handle_command
    seen: list = []

    def slow_handler(cfg, record, **kwargs):
        seen.append(record.get("update_id"))
        if record.get("update_id") == 1:
            spool({"command": "pause", "argument": "1h", "update_id": 2})
        return {"command": record.get("command"), "ok": True, "reply": ""}

    monkeypatch.setattr(daemon, "handle_command", slow_handler)
    first = daemon.consume_commands(cfg(), now=MOMENT)
    assert first["processed"] == 1
    assert seen == [1]
    pending = daemon.commands_path(cfg()).read_text(encoding="utf-8")
    assert '"update_id": 2' in pending

    monkeypatch.setattr(daemon, "handle_command", real)
    second = daemon.consume_commands(cfg(), now=MOMENT)
    assert second["processed"] == 1
    assert daemon.is_paused(cfg(), daemon.load_state(cfg()), now=MOMENT)


def test_a_leftover_processing_file_is_drained_first(monkeypatch):
    leftover = daemon.commands_path(cfg()).with_name(daemon.COMMANDS_NAME + ".processing")
    leftover.write_text(json.dumps({"command": "skip", "update_id": 9}) + "\n", encoding="utf-8")

    result = daemon.consume_commands(cfg(), now=MOMENT)

    assert result["processed"] == 1
    assert not leftover.exists()


# D4 ---------------------------------------------------------------------
def test_a_spooled_pause_applies_between_queue_ticks(tmp_path):
    def tick(cfg):
        spool({"command": "pause", "argument": "2h", "update_id": 1})
        return {"ok": True}

    second = MOMENT + timedelta(seconds=60)
    loop(tmp_path, iterations=2, now_fn=clock(MOMENT, second), tick=tick, queue_every_s=900)

    assert daemon.is_paused(cfg(), daemon.load_state(cfg()), now=second) is True
    assert not daemon.commands_path(cfg()).exists()


def test_a_paused_daemon_still_reads_resume(tmp_path):
    daemon.pause(cfg(), "2h", now=MOMENT)
    spool({"command": "resume", "update_id": 1})

    loop(tmp_path, iterations=1)

    assert daemon.is_paused(cfg(), daemon.load_state(cfg()), now=MOMENT) is False


# D10 (daemon state) -----------------------------------------------------
def test_save_state_does_not_use_a_shared_temp_name(tmp_path):
    target = tmp_path / "state.json"
    # A stale or concurrent writer's fixed-name temp must not block this one.
    (tmp_path / "state.json.tmp").mkdir()

    daemon.save_state(cfg(), {"loops": 1}, path=target)

    assert json.loads(target.read_text(encoding="utf-8"))["loops"] == 1


# D11 --------------------------------------------------------------------
def test_gpu_time_is_sampled_on_every_active_loop(tmp_path):
    samples: list = []
    moments = [MOMENT + timedelta(seconds=60 * n) for n in range(3)]
    loop(
        tmp_path,
        iterations=3,
        now_fn=clock(*moments),
        record_sample=lambda cfg, now=None: samples.append(now) or {"ok": True},
        queue_every_s=900,
    )

    assert samples == moments


# D17 --------------------------------------------------------------------
def test_a_world_writable_data_dir_is_not_trusted_for_commands(tmp_path):
    spool({"command": "pause", "argument": "2h", "update_id": 1})
    os.chmod(tmp_path / "data", 0o777)

    result = daemon.consume_commands(cfg(), now=MOMENT)

    assert result["ok"] is False
    assert result["processed"] == 0
    assert "writable" in result["reason"]
    assert daemon.commands_path(cfg()).exists()
    assert not daemon.is_paused(cfg(), daemon.load_state(cfg()), now=MOMENT)


def test_doctor_fails_a_group_writable_data_dir(tmp_path):
    os.chmod(tmp_path / "data", 0o770)

    checks = {check["check"]: check for check in daemon.doctor(cfg())["checks"]}

    assert checks["command spool trust"]["ok"] is False

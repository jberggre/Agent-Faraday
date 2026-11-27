"""One scheduler: the lock, the pause, the state projection and the commands."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from faraday_ops import config, daemon, needs_owner

MOMENT = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)


def cfg():
    return config.load()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    # Never read the owner's real Desktop goals file from a test.
    monkeypatch.setenv("FARADAY_GOALS_FILE", str(tmp_path / "no-goals.md"))
    (tmp_path / "data").mkdir()
    # The spool is an owner channel: only a private data dir is trusted.
    (tmp_path / "data").chmod(0o700)
    return tmp_path


def test_parse_duration_reads_the_forms_an_owner_types():
    assert daemon.parse_duration("2h") == 7200
    assert daemon.parse_duration("30m") == 1800
    assert daemon.parse_duration("45") == 2700
    assert daemon.parse_duration("90s") == 90
    with pytest.raises(ValueError):
        daemon.parse_duration("soon")
    with pytest.raises(ValueError):
        daemon.parse_duration("0h")


def test_pause_then_resume_round_trip(tmp_path):
    paused = daemon.pause(cfg(), "2h", now=MOMENT)
    assert paused["ok"] is True
    state = daemon.load_state(cfg())
    assert daemon.is_paused(cfg(), state, now=MOMENT) is True
    assert daemon.is_paused(cfg(), state, now=datetime(2026, 11, 22, 12, 0, tzinfo=UTC)) is False
    daemon.resume(cfg(), now=MOMENT)
    assert daemon.is_paused(cfg(), daemon.load_state(cfg()), now=MOMENT) is False


def test_the_lock_lets_one_daemon_in(tmp_path):
    path = tmp_path / "daemon.lock"
    first = daemon.Singleton(path)
    second = daemon.Singleton(path)
    assert first.acquire() is True
    holder = daemon.lock_holder(cfg(), path=path)
    assert holder["held"] is True
    assert holder["pid"] > 0
    assert holder["alive"] is True
    assert second.acquire() is False
    first.release()
    assert daemon.lock_holder(cfg(), path=path)["held"] is False
    assert second.acquire() is True
    second.release()


def test_a_stale_pid_is_not_a_held_lock(tmp_path):
    path = tmp_path / "daemon.lock"
    path.write_text("999999", encoding="utf-8")
    holder = daemon.lock_holder(cfg(), path=path)
    assert holder["held"] is False
    assert holder["alive"] is False


def test_one_iteration_runs_exactly_one_tick(tmp_path):
    ticks: list[str] = []
    result = daemon.run_loop(
        cfg(),
        iterations=1,
        interval_s=1,
        sleep=lambda seconds: None,
        now_fn=lambda: MOMENT,
        tick=lambda cfg: ticks.append("tick") or {"ok": True},
        sprint=lambda cfg, state, now=None: {"ran": False},
        record_sample=lambda cfg, now=None: {"ok": True},
        state_override=tmp_path / "state.json",
        lock_override=tmp_path / "daemon.lock",
    )
    assert result["ok"] is True
    assert ticks == ["tick"]
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["ticks"] == 1


def test_the_stop_file_ends_the_loop_before_any_work(tmp_path):
    ticks: list[str] = []
    daemon.stop_file(cfg()).parent.mkdir(parents=True, exist_ok=True)
    daemon.stop_file(cfg()).write_text("", encoding="utf-8")
    result = daemon.run_loop(
        cfg(),
        iterations=5,
        interval_s=1,
        sleep=lambda seconds: None,
        now_fn=lambda: MOMENT,
        tick=lambda cfg: ticks.append("tick") or {"ok": True},
        sprint=lambda cfg, state, now=None: {"ran": False},
        record_sample=lambda cfg, now=None: {"ok": True},
        state_override=tmp_path / "state.json",
        lock_override=tmp_path / "daemon.lock",
    )
    assert ticks == []
    assert "STOP" in result["reason"]


def test_a_paused_daemon_does_not_tick(tmp_path):
    daemon.pause(cfg(), "1h", now=MOMENT)
    ticks: list[str] = []
    daemon.run_loop(
        cfg(),
        iterations=1,
        interval_s=1,
        sleep=lambda seconds: None,
        now_fn=lambda: MOMENT,
        tick=lambda cfg: ticks.append("tick") or {"ok": True},
        sprint=lambda cfg, state, now=None: {"ran": False},
        record_sample=lambda cfg, now=None: {"ok": True},
        lock_override=tmp_path / "daemon.lock",
    )
    assert ticks == []


def test_a_running_loop_persists_liveness_without_a_tick(tmp_path):
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps(
            {
                "scheduler": "daemon",
                "loops": 4,
                "last_loop_at": "2026-11-22T08:00:00+00:00",
                "next_tick_at": (MOMENT + timedelta(hours=1)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    ticks: list[str] = []
    daemon.run_loop(
        cfg(),
        iterations=1,
        interval_s=1,
        sleep=lambda seconds: None,
        now_fn=lambda: MOMENT,
        tick=lambda cfg: ticks.append("tick") or {"ok": True},
        sprint=lambda cfg, state, now=None: {"ran": False},
        record_sample=lambda cfg, now=None: {"ok": True},
        state_override=state_path,
        lock_override=tmp_path / "daemon.lock",
    )
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert ticks == []
    assert saved["loops"] == 5
    assert saved["last_loop_at"] == MOMENT.isoformat()


def test_a_paused_loop_does_not_advance_liveness(tmp_path):
    state_path = tmp_path / "state.json"
    old_loop = "2026-11-22T08:00:00+00:00"
    state_path.write_text(
        json.dumps(
            {
                "scheduler": "daemon",
                "loops": 7,
                "last_loop_at": old_loop,
                "paused_until": (MOMENT + timedelta(hours=1)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    ticks: list[str] = []
    daemon.run_loop(
        cfg(),
        iterations=1,
        interval_s=1,
        sleep=lambda seconds: None,
        now_fn=lambda: MOMENT,
        tick=lambda cfg: ticks.append("tick") or {"ok": True},
        sprint=lambda cfg, state, now=None: {"ran": False},
        record_sample=lambda cfg, now=None: {"ok": True},
        state_override=state_path,
        lock_override=tmp_path / "daemon.lock",
    )
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert ticks == []
    assert saved["loops"] == 7
    assert saved["last_loop_at"] == old_loop


def test_a_restart_continues_the_persisted_loop_counter(tmp_path):
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps({"loops": 11, "last_loop_at": "2026-11-22T08:00:00+00:00"}),
        encoding="utf-8",
    )
    for _ in range(2):
        daemon.run_loop(
            cfg(),
            iterations=1,
            interval_s=1,
            sleep=lambda seconds: None,
            now_fn=lambda: MOMENT,
            tick=lambda cfg: {"ok": True},
            sprint=lambda cfg, state, now=None: {"ran": False},
            record_sample=lambda cfg, now=None: {"ok": True},
            state_override=state_path,
            lock_override=tmp_path / "daemon.lock",
        )
    assert json.loads(state_path.read_text(encoding="utf-8"))["loops"] == 13


def test_a_command_spool_is_drained_and_applied(tmp_path):
    spool = daemon.commands_path(cfg())
    spool.parent.mkdir(parents=True, exist_ok=True)
    spool.write_text(
        json.dumps({"command": "pause", "argument": "2h", "user_id": 42, "update_id": 1}) + "\n",
        encoding="utf-8",
    )
    result = daemon.consume_commands(cfg(), now=MOMENT)
    assert result["processed"] == 1
    assert daemon.is_paused(cfg(), daemon.load_state(cfg()), now=MOMENT) is True
    assert spool.exists() is False
    assert (tmp_path / "data" / "commands.log.jsonl").is_file()


def test_a_command_that_ran_is_not_replayed_when_its_log_is_unwritable(tmp_path):
    spool = daemon.commands_path(cfg())
    spool.parent.mkdir(parents=True, exist_ok=True)
    spool.write_text(
        json.dumps({"command": "pause", "argument": "2h", "user_id": 42, "update_id": 7})
        + "\n",
        encoding="utf-8",
    )
    # A directory where the log belongs makes the append fail after the command
    # has already run.
    (tmp_path / "data" / "commands.log.jsonl").mkdir()
    result = daemon.consume_commands(cfg(), now=MOMENT)
    assert result["ok"] is False
    assert "cannot append" in result["reason"]
    assert result["processed"] == 1
    assert spool.exists() is False, "a kept spool would run the command twice"


def test_approve_closes_the_item_and_never_merges(tmp_path):
    item = needs_owner.record(cfg(), title="Approve the duck", detail="variant B")["item"]
    spool = daemon.commands_path(cfg())
    spool.write_text(
        json.dumps({"command": "approve", "argument": item["id"], "user_id": 42, "update_id": 2}) + "\n",
        encoding="utf-8",
    )
    notifier = SimpleNamespace(delivers=False, sent=[], send=lambda text: notifier.sent.append(text))
    result = daemon.consume_commands(cfg(), now=MOMENT, notifier=notifier)
    assert result["results"][0]["ok"] is True
    assert needs_owner.open_items(cfg()) == []
    assert "Nothing was merged" in notifier.sent[0]
    assert item["id"] in notifier.sent[0]


def test_an_unknown_command_is_refused_politely(tmp_path):
    spool = daemon.commands_path(cfg())
    spool.write_text(json.dumps({"command": "deploy", "argument": ""}) + "\n", encoding="utf-8")
    notifier = SimpleNamespace(delivers=False, sent=[], send=lambda text: notifier.sent.append(text))
    result = daemon.consume_commands(cfg(), now=MOMENT, notifier=notifier)
    assert result["results"][0]["ok"] is False
    assert "Unknown command" in notifier.sent[0]


def test_doctor_names_what_is_missing(tmp_path):
    result = daemon.doctor(cfg())
    checks = {check["check"]: check for check in result["checks"]}
    assert "goals file" in checks
    assert checks["goals file"]["ok"] is False
    assert checks["daemon unit"]["ok"] is True
    assert result["ok"] is False  # a missing goals file is a deliberate finding


def test_doctor_accepts_a_live_daemon_lock(tmp_path):
    lock = daemon.Singleton(daemon.lock_path(cfg()))
    assert lock.acquire() is True
    try:
        result = daemon.doctor(cfg())
    finally:
        lock.release()
    checks = {check["check"]: check for check in result["checks"]}
    assert checks["lock"]["ok"] is True
    assert "already running" in checks["lock"]["detail"]


class _Delivering:
    """A channel that reaches a person, so the queue may mark the item."""

    delivers = True

    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


def test_a_delivered_decision_is_not_pushed_twice():
    needs_owner.record(
        cfg(), title="Approve the quote", detail="the price is set", kind="initiative_proposal"
    )
    channel = _Delivering()

    first = daemon.deliver_pending_decisions(cfg(), notifier=channel, now=MOMENT)
    second = daemon.deliver_pending_decisions(cfg(), notifier=channel, now=MOMENT)

    assert first["sent"] == 1
    assert second["sent"] == 0
    assert "Approve the quote" in channel.messages[0]


def test_the_tick_pushes_pending_decisions(tmp_path, monkeypatch):
    calls: list[str] = []

    def fake_deliver(cfg_value, *, notifier=None, now=None):
        calls.append("deliver")
        return {"ok": True, "sent": 1}

    monkeypatch.setattr(daemon, "deliver_pending_decisions", fake_deliver)
    result = daemon.run_loop(
        cfg(),
        iterations=1,
        interval_s=1,
        sleep=lambda seconds: None,
        now_fn=lambda: MOMENT,
        tick=lambda cfg: {"ok": True},
        sprint=lambda cfg, state, now=None: {"ran": False},
        record_sample=lambda cfg, now=None: {"ok": True},
        state_override=tmp_path / "state.json",
        lock_override=tmp_path / "daemon.lock",
    )

    assert calls == ["deliver"]
    assert result["notified"] == 1


def test_a_broken_command_does_not_wedge_the_rest_of_the_spool(tmp_path, monkeypatch):
    spool = daemon.commands_path(cfg())
    spool.parent.mkdir(parents=True, exist_ok=True)
    spool.write_text(
        json.dumps({"command": "explode", "user_id": 42, "update_id": 3})
        + "\n"
        + json.dumps({"command": "pause", "argument": "2h", "user_id": 42, "update_id": 4})
        + "\n",
        encoding="utf-8",
    )
    real = daemon.handle_command

    def flaky(cfg_value, record, **kwargs):
        if record.get("command") == "explode":
            raise RuntimeError("boom")
        return real(cfg_value, record, **kwargs)

    monkeypatch.setattr(daemon, "handle_command", flaky)
    notifier = SimpleNamespace(delivers=False, sent=[], send=lambda text: notifier.sent.append(text))
    result = daemon.consume_commands(cfg(), now=MOMENT, notifier=notifier)

    assert result["processed"] == 2
    assert result["results"][0]["ok"] is False
    assert "RuntimeError: boom" in result["results"][0]["reason"]
    assert result["results"][1]["ok"] is True
    assert daemon.is_paused(cfg(), daemon.load_state(cfg()), now=MOMENT) is True
    assert spool.exists() is False


def test_a_broken_sprint_is_journaled_and_the_heartbeat_continues(tmp_path):
    ticks: list[str] = []

    def broken(cfg_value, state, *, now=None):
        raise RuntimeError("model launch failed")

    result = daemon.run_loop(
        cfg(),
        iterations=2,
        interval_s=1,
        sleep=lambda seconds: None,
        now_fn=lambda: MOMENT,
        tick=lambda cfg: ticks.append("tick") or {"ok": True},
        sprint=broken,
        record_sample=lambda cfg, now=None: {"ok": True},
        state_override=tmp_path / "state.json",
        lock_override=tmp_path / "daemon.lock",
    )

    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert result["ok"] is True
    assert result["loops"] == 2
    assert ticks == ["tick"]
    assert "sprint: RuntimeError: model launch failed" in saved["last_error"]
    journal = (tmp_path / "data" / "autonomy.jsonl").read_text(encoding="utf-8")
    assert "sprint_error" in journal

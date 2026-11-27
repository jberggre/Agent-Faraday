"""Regressions for the fresh-eyes review of the daemon.

Three defects that the original suite did not catch:

* a `/pause` command was written to disk and then overwritten by the loop's
  stale in-memory state, so pausing from Telegram did nothing;
* the GPU counter credited 15 s per reading while the daemon samples every 60 s,
  so a day's measured spend was a quarter of the truth;
* `/focus` was stored and shown but never changed a ranking, while its reply said
  it did.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from faraday_ops import budget, config, daemon, desktop, sprint, work_queue

MOMENT = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)


def test_a_pause_command_survives_the_loop(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    tmp_path.chmod(0o700)  # the spool is only read from a private data dir
    (tmp_path / "data").mkdir(exist_ok=True)
    cfg = config.load()
    spool = daemon.commands_path(cfg)
    spool.parent.mkdir(parents=True, exist_ok=True)
    spool.write_text(
        json.dumps(
            {
                "at": MOMENT.isoformat(),
                "command": "pause",
                "argument": "2h",
                "user_id": 7,
                "chat_id": 7,
                "update_id": 1,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    ticks: list[str] = []
    result = daemon.run_loop(
        cfg,
        iterations=1,
        interval_s=1,
        sleep=lambda seconds: None,
        now_fn=lambda: MOMENT,
        tick=lambda cfg: ticks.append("tick") or {"ok": True},
        sprint=lambda cfg, state, now=None: {"ran": False},
        record_sample=lambda cfg, now=None: {"ok": True},
    )
    assert result["ok"] is True
    # Commands are read before the pause check now, so the pause stops this
    # very iteration instead of the next one.
    assert ticks == []
    state = daemon.load_state(cfg)
    assert state["paused_until"] is not None, "the loop overwrote the owner's pause"
    assert daemon.is_paused(cfg, now=MOMENT) is True
    assert result["state"]["last_commands"]["processed"] == 1


def test_a_focus_command_survives_the_loop(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    (tmp_path / "data").mkdir(exist_ok=True)
    cfg = config.load()
    spool = daemon.commands_path(cfg)
    spool.parent.mkdir(parents=True, exist_ok=True)
    spool.write_text(
        json.dumps(
            {
                "at": MOMENT.isoformat(),
                "command": "focus",
                "argument": "revenue",
                "user_id": 7,
                "chat_id": 7,
                "update_id": 2,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    daemon.run_loop(
        cfg,
        iterations=1,
        interval_s=1,
        sleep=lambda seconds: None,
        now_fn=lambda: MOMENT,
        tick=lambda cfg: {"ok": True},
        sprint=lambda cfg, state, now=None: {"ran": False},
        record_sample=lambda cfg, now=None: {"ok": True},
    )
    assert daemon.load_state(cfg)["focus"] == "revenue"


def test_a_broken_command_handler_does_not_kill_the_daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    (tmp_path / "data").mkdir(exist_ok=True)
    cfg = config.load()
    spool = daemon.commands_path(cfg)
    spool.parent.mkdir(parents=True, exist_ok=True)
    spool.write_text("{not json\n", encoding="utf-8")
    ticks: list[str] = []
    result = daemon.run_loop(
        cfg,
        iterations=1,
        interval_s=1,
        sleep=lambda seconds: None,
        now_fn=lambda: MOMENT,
        tick=lambda cfg: ticks.append("tick") or {"ok": True},
        sprint=lambda cfg, state, now=None: {"ran": False},
        record_sample=lambda cfg, now=None: {"ok": True},
    )
    assert result["ok"] is True
    assert ticks == ["tick"]


def test_gpu_minutes_follow_the_actual_sampling_interval(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    cfg = config.load()
    sample = budget.GpuSample(util_pct=80.0, temp_c=55.0, memory_mb=4096.0, measured=True)
    first = budget.record_sample(cfg, sample=sample, now=MOMENT)
    second = budget.record_sample(cfg, sample=sample, now=MOMENT + timedelta(seconds=60))
    assert round(second["minutes"] - first["minutes"], 2) == 1.0, (
        "a 60 s interval at 80 % utilisation is one GPU minute"
    )


def test_a_long_gap_is_not_credited_as_gpu_work(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    cfg = config.load()
    sample = budget.GpuSample(util_pct=95.0, temp_c=55.0, measured=True)
    budget.record_sample(cfg, sample=sample, now=MOMENT)
    after = budget.record_sample(cfg, sample=sample, now=MOMENT + timedelta(hours=8))
    assert after["minutes"] <= 5.25, "an overnight stop must not bill as GPU minutes"


def test_focus_breaks_ties_inside_a_tier_but_never_outranks_security():
    revenue = {"tier": 1, "score": 5.0, "source": "margins"}
    cad = {"tier": 1, "score": 5.0, "source": "cad"}
    security = {"tier": 0, "score": 1.0, "source": "watchman"}
    ordered = sorted([cad, revenue], key=lambda job: work_queue.sort_key(job, "revenue"))
    assert ordered[0] is revenue
    across = sorted([revenue, security], key=lambda job: work_queue.sort_key(job, "revenue"))
    assert across[0] is security


def test_presence_measures_idle_without_xprintidle(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DISPLAY", ":1")
    cfg = config.load()
    monkeypatch.setattr(desktop, "idle_ms", lambda: (5_000, ""))
    monkeypatch.setattr(sprint.budget_mod, "compute_usage", lambda: ({}, ""))
    busy = sprint.presence(cfg, lease=tmp_path / "lease")
    assert busy["busy"] is True
    assert "idle 5s" in busy["reason"]

    monkeypatch.setattr(desktop, "idle_ms", lambda: (600_000, ""))
    quiet = sprint.presence(cfg, lease=tmp_path / "lease")
    assert quiet["busy"] is False

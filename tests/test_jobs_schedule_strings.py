"""Q3: schedule strings the scheduler cannot read must be refused, and daily times read in local time."""
from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from faraday_ops.jobs import runner

ZONE = ZoneInfo("Etc/GMT+5")  # UTC-5 all year (POSIX names flip the sign)


def _cfg(tmp_path: Path) -> dict:
    return {"paths": {"data_dir": str(tmp_path)}, "data_dir": str(tmp_path)}


def test_a_mistyped_daily_time_is_never_due():
    assert runner.is_job_due(
        {"schedule": "daily 9am", "enabled": True},
        now=datetime(2026, 12, 11, 20, 0, tzinfo=UTC),
        last_run_at=None,
    ) is False


def test_schedule_problem_names_the_bad_string():
    problem = runner.schedule_problem("daily 9am")
    assert problem is not None
    assert "'daily 9am'" in problem
    assert "daily HH:MM" in problem


@pytest.mark.parametrize(
    "schedule",
    ["on_demand", "hourly", "weekly", "daily", "daily 07:30", "every 2h", "every 15m", " Daily 07:30 "],
)
def test_valid_schedules_have_no_problem(schedule):
    assert runner.schedule_problem(schedule) is None


@pytest.mark.parametrize(
    "schedule",
    ["daily 25:00", "daily 7", "every 0h", "every xh", "every 2d", "fortnightly"],
)
def test_bad_schedules_have_a_problem(schedule):
    assert runner.schedule_problem(schedule) is not None


def test_now_is_local_time(monkeypatch):
    monkeypatch.setenv("TZ", "Etc/GMT+5")
    time.tzset()
    try:
        assert runner._now().utcoffset() == timedelta(hours=-5)
    finally:
        # Restore the zone after monkeypatch has restored TZ.
        monkeypatch.undo()
        time.tzset()


def test_daily_time_is_read_in_the_zone_of_now():
    job = {"schedule": "daily 09:00", "enabled": True}
    assert runner.is_job_due(job, now=datetime(2026, 12, 11, 8, 30, tzinfo=ZONE), last_run_at=None) is False
    assert runner.is_job_due(job, now=datetime(2026, 12, 11, 9, 30, tzinfo=ZONE), last_run_at=None) is True


def test_ran_today_uses_the_local_date():
    job = {"schedule": "daily 09:00", "enabled": True}
    # 2026-12-12T02:00:00+00:00 is 2026-12-11 21:00 at UTC-5, i.e. yesterday locally.
    assert runner.is_job_due(
        job,
        now=datetime(2026, 12, 12, 9, 30, tzinfo=ZONE),
        last_run_at="2026-12-12T02:00:00+00:00",
    ) is True


def test_tick_logs_a_bad_schedule(tmp_path: Path, caplog):
    cfg = _cfg(tmp_path)
    jobs_doc = {
        "day_jobs": [
            {"id": "d1", "kind": "day", "title": "Mistyped", "prompt": "Run", "schedule": "daily 9am", "gate_mode": "shadow", "count_gpu": False, "enabled": True},
        ],
        "side_jobs": [],
    }
    (tmp_path / "jobs.json").write_text(json.dumps(jobs_doc), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="faraday_ops.jobs.runner"):
        results = runner.tick_scheduled_jobs(cfg, now=datetime(2026, 12, 11, 20, 0, tzinfo=UTC))

    assert results == []
    assert any("daily 9am" in rec.message for rec in caplog.records)
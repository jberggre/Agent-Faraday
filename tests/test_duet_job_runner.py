"""D5: Scheduled day/side job runner, GPU budget gating, shadow mode, and owner-only done."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from faraday_ops.jobs.runner import (
    is_job_due,
    list_job_runs,
    mark_job_run_done,
    run_job,
    tick_scheduled_jobs,
)


def _cfg(tmp_path: Path) -> dict:
    return {"paths": {"data_dir": str(tmp_path)}, "data_dir": str(tmp_path)}


def test_is_job_due_handles_on_demand_intervals_and_daily():
    now = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
    assert is_job_due({"schedule": "on_demand", "enabled": True}, now=now) is False
    assert is_job_due({"schedule": "every 2h", "enabled": False}, now=now) is False
    assert is_job_due({"schedule": "every 2h", "enabled": True}, now=now, last_run_at=None) is True
    assert is_job_due(
        {"schedule": "every 2h", "enabled": True},
        now=now,
        last_run_at=(now - timedelta(minutes=30)).isoformat(),
    ) is False
    assert is_job_due(
        {"schedule": "every 2h", "enabled": True},
        now=now,
        last_run_at=(now - timedelta(hours=3)).isoformat(),
    ) is True
    assert is_job_due(
        {"schedule": "daily 08:30", "enabled": True},
        now=now,
        last_run_at=(now - timedelta(days=1)).isoformat(),
    ) is True
    assert is_job_due(
        {"schedule": "daily 08:30", "enabled": True},
        now=now,
        last_run_at=datetime(2026, 12, 4, 8, 35, tzinfo=UTC).isoformat(),
    ) is False


def test_run_job_honors_shadow_mode_gpu_budget_and_owner_only_done(tmp_path: Path):
    cfg = _cfg(tmp_path)
    seen: list[dict] = []

    def _exec(job: dict, *, shadow: bool, seat: str) -> dict:
        seen.append({"id": job["id"], "shadow": shadow, "seat": seat})
        return {"ok": True, "summary": "Drafted 2 follow-ups (shadow only)"}

    job = {
        "id": "job-1",
        "kind": "day",
        "title": "Invoice follow-up",
        "prompt": "Check unpaid invoices",
        "schedule": "on_demand",
        "seat": "builder",
        "gate_mode": "shadow",
        "count_gpu": True,
        "enabled": True,
    }

    # Blocked when GPU gate refuses and count_gpu is True.
    blocked = run_job(job, cfg, executor=_exec, gpu_gate=lambda c: (False, "GPU budget exhausted"))
    assert blocked["status"] == "blocked"
    assert "GPU" in blocked["detail"]
    assert seen == []

    # Runs cleanly when GPU gate allows; shadow=True; never auto-marked done.
    record = run_job(job, cfg, executor=_exec, gpu_gate=lambda c: (True, "ok"))
    assert record["status"] == "awaiting_owner_done"
    assert record["shadow"] is True
    assert seen == [{"id": "job-1", "shadow": True, "seat": "builder"}]

    # Non-owner cannot mark job run done.
    with pytest.raises(PermissionError):
        mark_job_run_done(cfg, record["run_id"], by="agent")

    # Owner CAN mark job run done.
    done = mark_job_run_done(cfg, record["run_id"], by="owner")
    assert done["status"] == "done"
    assert done["completed_by"] == "owner"

    # Stored in Tasks/job_runs view.
    runs = list_job_runs(cfg)
    assert len(runs) == 2
    assert any(r["run_id"] == record["run_id"] and r["status"] == "done" for r in runs)


def test_tick_scheduled_jobs_runs_only_due_enabled_jobs(tmp_path: Path):
    cfg = _cfg(tmp_path)
    jobs_doc = {
        "day_jobs": [
            {"id": "d1", "kind": "day", "title": "Hourly check", "prompt": "Check", "schedule": "every 1h", "gate_mode": "shadow", "count_gpu": False, "enabled": True},
            {"id": "d2", "kind": "day", "title": "Manual job", "prompt": "Run manually", "schedule": "on_demand", "gate_mode": "shadow", "count_gpu": False, "enabled": True},
        ],
        "side_jobs": [
            {"id": "s1", "kind": "side", "title": "Disabled job", "prompt": "Off", "schedule": "every 1h", "gate_mode": "shadow", "count_gpu": False, "enabled": False},
        ],
        "gpu_exempt": [],
    }
    (tmp_path / "jobs.json").write_text(json.dumps(jobs_doc), encoding="utf-8")

    ran: list[str] = []
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    results = tick_scheduled_jobs(
        cfg,
        now=now,
        executor=lambda job, *, shadow, seat: (ran.append(job["id"]) or {"ok": True, "summary": "done"}),
        gpu_gate=lambda c: (True, "ok"),
    )
    assert ran == ["d1"]
    assert len(results) == 1
    assert results[0]["job_id"] == "d1"

    # Second tick 5 minutes later must not re-run d1.
    results2 = tick_scheduled_jobs(
        cfg,
        now=now + timedelta(minutes=5),
        executor=lambda job, *, shadow, seat: (ran.append(job["id"]) or {"ok": True, "summary": "done"}),
        gpu_gate=lambda c: (True, "ok"),
    )
    assert results2 == []
    assert ran == ["d1"]

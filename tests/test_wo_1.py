"""Fix for #1 — GPU budget gate fails open in faraday_ops/jobs/runner.py.

The old code imported a non-existent ``faraday_ops.gpu_budget`` module and called
``may_spend_gpu(cfg)`` without the required *sample* argument, falling through to
``ok=True`` on any exception.  A job with ``count_gpu: True`` therefore ran on a
machine with no GPU sampler.

The fix calls ``budget.sample_gpu()`` then ``budget.may_spend_gpu(cfg, sample)``
and returns ``ok=False`` on any exception — never defaults to allowed.
"""
from __future__ import annotations

import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from faraday_ops.jobs import runner


def _make_cfg(data_dir: str) -> dict[str, Any]:
    """Return a minimal cfg dict pointing at *data_dir*."""
    return {"paths": {"data_dir": data_dir}}


# ---------------------------------------------------------------------------
# Test 1 — sampler raises → job is refused and reason is recorded
# ---------------------------------------------------------------------------

def test_gpu_gate_refuses_when_sampler_raises():
    """When the GPU gate raises, the job must be blocked (not allowed)."""
    with tempfile.TemporaryDirectory() as td:
        cfg = _make_cfg(td)
        now = datetime(2025, 6, 1, 10, 0, 0, tzinfo=UTC)

        job = {"id": "j1", "title": "test job", "count_gpu": True}

        # Patch sample_gpu to raise, exercising the fixed fallback path.
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "faraday_ops.budget.sample_gpu",
                lambda: (_ for _ in ()).throw(RuntimeError("nvidia-smi not found")),
            )
            result = runner.run_job(job, cfg, gpu_gate=None, now=now)

        assert result["status"] == "blocked"
        assert "gpu gate error" in result["detail"].lower()

        # Verify the refusal was persisted to job_runs.json
        runs_path = Path(td) / "job_runs.json"
        assert runs_path.exists()
        runs = json.loads(runs_path.read_text())
        assert len(runs) == 1
        assert runs[0]["status"] == "blocked"
        assert "gpu gate error" in runs[0]["detail"].lower()


# ---------------------------------------------------------------------------
# Test 2 — count_gpu=False bypasses the gate entirely
# ---------------------------------------------------------------------------

def test_count_gpu_false_bypasses_gate():
    """A job with count_gpu: False should run normally regardless of gate state."""
    with tempfile.TemporaryDirectory() as td:
        cfg = _make_cfg(td)
        now = datetime(2025, 6, 1, 10, 0, 0, tzinfo=UTC)

        def always_fails_gate(cfg):
            return False, "should not be called"

        job = {"id": "j2", "title": "gpu-exempt job", "count_gpu": False}
        result = runner.run_job(job, cfg, gpu_gate=always_fails_gate, now=now)

        assert result["status"] == "awaiting_owner_done"
        # No refusal should be recorded
        runs_path = Path(td) / "job_runs.json"
        if runs_path.exists():
            runs = json.loads(runs_path.read_text())
            assert all(r["status"] != "blocked" for r in runs)


# ---------------------------------------------------------------------------
# Test 3 — gate succeeds → job runs normally
# ---------------------------------------------------------------------------

def test_gpu_gate_success_allows_job():
    """When the GPU gate returns ok=True, the job should execute."""
    with tempfile.TemporaryDirectory() as td:
        cfg = _make_cfg(td)
        now = datetime(2025, 6, 1, 10, 0, 0, tzinfo=UTC)

        def passing_gate(cfg):
            return True, ""

        job = {"id": "j3", "title": "gpu-ok job", "count_gpu": True}
        result = runner.run_job(job, cfg, gpu_gate=passing_gate, now=now)

        assert result["status"] == "awaiting_owner_done"


# ---------------------------------------------------------------------------
# Test 4 — gate returns ok=False → job is blocked with reason
# ---------------------------------------------------------------------------

def test_gpu_gate_rejection_records_reason():
    """When the GPU gate returns ok=False, the refusal reason must be recorded."""
    with tempfile.TemporaryDirectory() as td:
        cfg = _make_cfg(td)
        now = datetime(2025, 6, 1, 10, 0, 0, tzinfo=UTC)

        def rejecting_gate(cfg):
            return False, "gpu at 80C is above the 72C start ceiling"

        job = {"id": "j4", "title": "hot gpu job", "count_gpu": True}
        result = runner.run_job(job, cfg, gpu_gate=rejecting_gate, now=now)

        assert result["status"] == "blocked"
        assert "80C" in result["detail"] or "72C" in result["detail"]

        runs_path = Path(td) / "job_runs.json"
        assert runs_path.exists()
        runs = json.loads(runs_path.read_text())
        assert len(runs) == 1
        assert runs[0]["status"] == "blocked"
        assert "80C" in runs[0]["detail"] or "72C" in runs[0]["detail"]

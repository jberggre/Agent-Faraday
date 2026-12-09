"""Tests that WorkbenchService uses the scheduler's jobs.json and never loses jobs."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from faraday_ops.jobs import runner as runner_mod
from faraday_ops.workbench import service as service_mod
from faraday_ops.workbench.errors import WorkbenchError


def _make_service(tmp_path: Path) -> service_mod.WorkbenchService:
    wb = service_mod.WorkbenchService.__new__(service_mod.WorkbenchService)
    wb.cfg = {"paths": {"data_dir": str(tmp_path / "data")}}
    wb.workspace_service = None
    return wb


def test_create_job_refuses_a_corrupt_jobs_file(tmp_path: Path):
    wb = _make_service(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    corrupt = b'{"side_jobs": [{"id": "x1"'
    (data_dir / "jobs.json").write_bytes(corrupt)

    with pytest.raises(WorkbenchError) as exc_info:
        wb.create_job({"kind": "side", "prompt": "new job"})

    assert exc_info.value.status == 409
    assert exc_info.value.code == "jobs_file_corrupt"
    assert (data_dir / "jobs.json").read_bytes() == corrupt


def test_toggle_job_gpu_refuses_a_corrupt_jobs_file(tmp_path: Path):
    wb = _make_service(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    corrupt = b'{"side_jobs": [{"id": "x1"'
    (data_dir / "jobs.json").write_bytes(corrupt)

    with pytest.raises(WorkbenchError) as exc_info:
        wb.toggle_job_gpu({"id": "x1", "count_gpu": False})

    assert exc_info.value.status == 409
    assert exc_info.value.code == "jobs_file_corrupt"
    assert (data_dir / "jobs.json").read_bytes() == corrupt


def test_create_job_keeps_legacy_jobs(tmp_path: Path):
    wb = _make_service(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    legacy = [{"id": "x1", "title": "legacy"}]
    (data_dir / "jobs.json").write_text(json.dumps(legacy), encoding="utf-8")

    result = wb.create_job({"kind": "side", "prompt": "new job"})

    assert result["ok"] is True
    assert len(result["side_jobs"]) == 1
    assert result["side_jobs"][0]["prompt"] == "new job"
    assert len(result["day_jobs"]) == 1
    assert result["day_jobs"][0]["id"] == "x1"


def test_create_job_keeps_other_keys(tmp_path: Path):
    wb = _make_service(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    doc = {
        "side_jobs": [],
        "day_jobs": [],
        "gpu_exempt": ["abc"],
        "note": "keep",
    }
    (data_dir / "jobs.json").write_text(json.dumps(doc), encoding="utf-8")

    result = wb.create_job({"kind": "side", "prompt": "new job"})

    assert result["ok"] is True
    assert result["note"] == "keep"
    assert result["gpu_exempt"] == ["abc"]


def test_app_and_scheduler_use_the_same_jobs_file(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "d"))
    cfg: dict = {}
    wb = service_mod.WorkbenchService.__new__(service_mod.WorkbenchService)
    wb.cfg = cfg
    wb.workspace_service = None

    service_path = wb._jobs_file()
    runner_path = runner_mod._data_dir(cfg) / "jobs.json"
    expected_path = tmp_path / "d" / "jobs.json"

    assert service_path == runner_path
    assert service_path == expected_path
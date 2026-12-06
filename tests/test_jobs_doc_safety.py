"""Tests that gpu_exempt and other extra keys survive jobs.json saves."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from faraday_ops.jobs.runner import JobsFileCorrupt, _load_jobs_doc, _save_job_runs, _save_jobs_doc, tick_scheduled_jobs
from faraday_ops.roadmap import add_card, hand_card_to_agent


def test_gpu_exempt_survives_a_tick(tmp_path: Path):
    cfg = {"paths": {"data_dir": str(tmp_path)}}
    jobs_doc = {
        "day_jobs": [
            {
                "id": "d1",
                "kind": "day",
                "title": "Every minute job",
                "prompt": "Run",
                "schedule": "every 1m",
                "gate_mode": "shadow",
                "count_gpu": False,
                "enabled": True,
            }
        ],
        "side_jobs": [],
        "gpu_exempt": ["abc"],
        "note": "keep",
    }
    (tmp_path / "jobs.json").write_text(json.dumps(jobs_doc), encoding="utf-8")

    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    results = tick_scheduled_jobs(
        cfg,
        now=now,
        executor=lambda job, *, shadow, seat: {"ok": True, "summary": "done"},
        gpu_gate=lambda c: (True, "ok"),
    )
    assert len(results) == 1

    saved = json.loads((tmp_path / "jobs.json").read_text(encoding="utf-8"))
    assert saved["gpu_exempt"] == ["abc"]
    assert saved["note"] == "keep"
    assert saved["day_jobs"][0]["last_run_at"] is not None


def test_gpu_exempt_survives_a_roadmap_hand_off(tmp_path: Path):
    cfg = {"paths": {"data_dir": str(tmp_path)}}
    project = tmp_path / "project"
    project.mkdir()

    jobs_doc = {
        "day_jobs": [],
        "side_jobs": [],
        "gpu_exempt": ["abc"],
        "note": "keep",
    }
    (tmp_path / "jobs.json").write_text(json.dumps(jobs_doc), encoding="utf-8")

    card = add_card(project, title="Test card", detail="Do something")
    result = hand_card_to_agent(project, card["id"], cfg=cfg, schedule="daily")
    assert result["ok"] is True

    saved = json.loads((tmp_path / "jobs.json").read_text(encoding="utf-8"))
    assert saved["gpu_exempt"] == ["abc"]
    assert saved["note"] == "keep"
    assert len(saved["day_jobs"]) == 1
    assert saved["day_jobs"][0]["title"] == "Test card"


def test_corrupt_jobs_file_is_not_overwritten_by_a_hand_off(tmp_path: Path):
    """A corrupt jobs.json must cause hand_card_to_agent to raise, not silently overwrite."""
    cfg = {"paths": {"data_dir": str(tmp_path)}}
    project = tmp_path / "project"
    project.mkdir()

    corrupt_bytes = '{"day_jobs": ['
    (tmp_path / "jobs.json").write_text(corrupt_bytes, encoding="utf-8")

    card = add_card(project, title="Test card", detail="Do something")

    with pytest.raises(JobsFileCorrupt):
        hand_card_to_agent(project, card["id"], cfg=cfg, schedule="daily")

    # The file must be unchanged — still the original corrupt bytes.
    assert (tmp_path / "jobs.json").read_text(encoding="utf-8") == corrupt_bytes


def test_strict_load_reports_the_corrupt_file(tmp_path: Path):
    """_load_jobs_doc with strict=True raises JobsFileCorrupt naming the file."""
    cfg = {"paths": {"data_dir": str(tmp_path)}}
    (tmp_path / "jobs.json").write_text("not json at all", encoding="utf-8")

    with pytest.raises(JobsFileCorrupt) as exc_info:
        _load_jobs_doc(cfg, strict=True)

    assert "jobs.json" in str(exc_info.value)


def test_tick_leaves_a_corrupt_jobs_file_untouched(tmp_path: Path):
    """tick_scheduled_jobs returns [] and does not overwrite a corrupt jobs.json."""
    cfg = {"paths": {"data_dir": str(tmp_path)}}
    corrupt_bytes = '{"day_jobs": ['
    (tmp_path / "jobs.json").write_text(corrupt_bytes, encoding="utf-8")

    results = tick_scheduled_jobs(cfg, now=datetime(2026, 1, 1, 12, 0, tzinfo=UTC))
    assert results == []
    assert (tmp_path / "jobs.json").read_text(encoding="utf-8") == corrupt_bytes


def test_save_jobs_doc_reraises_the_replace_error(tmp_path: Path, monkeypatch):
    """_save_jobs_doc must re-raise the original OSError from os.replace, not a Bad file descriptor."""
    cfg = {"paths": {"data_dir": str(tmp_path)}}
    doc = {"day_jobs": [], "side_jobs": []}

    def fake_replace(src, dst):
        raise OSError("boom")

    monkeypatch.setattr("os.replace", fake_replace)

    with pytest.raises(OSError) as exc_info:
        _save_jobs_doc(cfg, doc)

    assert str(exc_info.value) == "boom"


def test_save_job_runs_reraises_the_replace_error(tmp_path: Path, monkeypatch):
    """_save_job_runs must re-raise the original OSError from os.replace, not a Bad file descriptor."""
    cfg = {"paths": {"data_dir": str(tmp_path)}}
    runs = [{"run_id": "test"}]

    def fake_replace(src, dst):
        raise OSError("boom")

    monkeypatch.setattr("os.replace", fake_replace)

    with pytest.raises(OSError) as exc_info:
        _save_job_runs(cfg, runs)

    assert str(exc_info.value) == "boom"


def test_failed_save_leaves_no_temp_file(tmp_path: Path, monkeypatch):
    """After a failed save, no *.tmp file should be left in the data directory."""
    cfg = {"paths": {"data_dir": str(tmp_path)}}
    doc = {"day_jobs": [], "side_jobs": []}

    def fake_replace(src, dst):
        raise OSError("boom")

    monkeypatch.setattr("os.replace", fake_replace)

    with pytest.raises(OSError):
        _save_jobs_doc(cfg, doc)

    # Check no temp files are left behind
    tmp_files = list(tmp_path.glob("*.tmp"))
    assert len(tmp_files) == 0


def test_tick_leaves_a_jobs_file_that_is_not_utf8_untouched(tmp_path: Path):
    """A jobs.json that is not UTF-8 is corrupt too: tick returns [] and keeps the bytes."""
    cfg = {"paths": {"data_dir": str(tmp_path)}}
    corrupt_bytes = b"\xff\xfe\x00not utf-8"
    (tmp_path / "jobs.json").write_bytes(corrupt_bytes)

    results = tick_scheduled_jobs(cfg, now=datetime(2026, 1, 1, 12, 0, tzinfo=UTC))
    assert results == []
    assert (tmp_path / "jobs.json").read_bytes() == corrupt_bytes


def test_strict_load_reports_a_jobs_file_that_is_not_utf8(tmp_path: Path):
    """strict=True raises JobsFileCorrupt for undecodable bytes; the default returns {}."""
    cfg = {"paths": {"data_dir": str(tmp_path)}}
    (tmp_path / "jobs.json").write_bytes(b"\xff\xfe\x00not utf-8")

    with pytest.raises(JobsFileCorrupt):
        _load_jobs_doc(cfg, strict=True)
    assert _load_jobs_doc(cfg) == {}

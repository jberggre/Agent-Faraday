"""WO-2 tests: hand_card_to_agent writes jobs.json in {day_jobs, side_jobs} format;
legacy list-shaped files load without error; a handed-off card runs on tick."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


from faraday_ops.jobs.runner import (
    _load_jobs_doc,
    _save_jobs_doc,
    tick_scheduled_jobs,
)
from faraday_ops.roadmap import hand_card_to_agent


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_cfg(tmp_path: Path) -> dict[str, Any]:
    return {"data_dir": str(tmp_path)}


def _make_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    # Write a minimal roadmap so hand_card_to_agent can find the card.
    bp = project / ".faraday"
    bp.mkdir(exist_ok=True)
    (bp / "roadmap.json").write_text(
        json.dumps({
            "cards": [
                {
                    "id": "card-1",
                    "title": "Test card",
                    "detail": "Do something",
                    "column": "backlog",
                }
            ]
        })
    )
    return project


# ---------------------------------------------------------------------------
# _load_jobs_doc / _save_jobs_doc unit tests
# ---------------------------------------------------------------------------

def test_load_jobs_doc_empty_cfg(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    assert _load_jobs_doc(cfg) == {}


def test_load_jobs_doc_legacy_list(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    (tmp_path / "jobs.json").write_text(json.dumps([{"id": "old"}]))
    doc = _load_jobs_doc(cfg)
    assert doc == {"day_jobs": [{"id": "old"}], "side_jobs": []}


def test_load_jobs_doc_dict_format(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    (tmp_path / "jobs.json").write_text(
        json.dumps({"day_jobs": [{"id": "a"}], "side_jobs": [{"id": "b"}]})
    )
    doc = _load_jobs_doc(cfg)
    assert doc == {"day_jobs": [{"id": "a"}], "side_jobs": [{"id": "b"}]}


def test_save_jobs_doc_roundtrip(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    doc = {"day_jobs": [{"id": "x"}], "side_jobs": []}
    _save_jobs_doc(cfg, doc)
    loaded = _load_jobs_doc(cfg)
    assert loaded == doc


def test_save_jobs_doc_creates_file(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    _save_jobs_doc(cfg, {"day_jobs": [], "side_jobs": []})
    assert (tmp_path / "jobs.json").exists()


# ---------------------------------------------------------------------------
# hand_card_to_agent integration
# ---------------------------------------------------------------------------

def test_hand_card_creates_day_job(tmp_path: Path):
    project = _make_project(tmp_path)
    cfg = _make_cfg(tmp_path)
    result = hand_card_to_agent(project, "card-1", cfg=cfg, schedule="daily")
    assert result["ok"] is True
    assert result["job"]["title"] == "Test card"

    # Verify jobs.json has the correct structure.
    doc = _load_jobs_doc(cfg)
    assert len(doc.get("day_jobs", [])) == 1
    job = doc["day_jobs"][0]
    assert job["title"] == "Test card"
    assert job["schedule"] == "daily"


def test_hand_card_appends_to_existing_day_jobs(tmp_path: Path):
    project = _make_project(tmp_path)
    cfg = _make_cfg(tmp_path)

    # Pre-seed a day_job.
    (tmp_path / "jobs.json").write_text(
        json.dumps({"day_jobs": [{"id": "pre-existing", "schedule": "hourly"}], "side_jobs": []})
    )

    hand_card_to_agent(project, "card-1", cfg=cfg, schedule="daily")

    doc = _load_jobs_doc(cfg)
    assert len(doc["day_jobs"]) == 2


def test_hand_card_with_legacy_list_file(tmp_path: Path):
    """Legacy list-shaped jobs.json should be treated as day_jobs."""
    project = _make_project(tmp_path)
    cfg = _make_cfg(tmp_path)

    # Legacy format: bare array.
    (tmp_path / "jobs.json").write_text(json.dumps([{"id": "legacy-1", "schedule": "weekly"}]))

    result = hand_card_to_agent(project, "card-1", cfg=cfg, schedule="daily")
    assert result["ok"] is True

    doc = _load_jobs_doc(cfg)
    # Legacy item should be in day_jobs; new card appended.
    assert len(doc["day_jobs"]) == 2
    assert doc["side_jobs"] == []


# ---------------------------------------------------------------------------
# tick_scheduled_jobs with handed-off card
# ---------------------------------------------------------------------------

def test_handed_card_runs_on_tick(tmp_path: Path):
    project = _make_project(tmp_path)
    cfg = _make_cfg(tmp_path)

    now = datetime(2025, 1, 1, 8, 0, 0, tzinfo=UTC)

    # Hand off a card with "daily" schedule (due at 07:00, which is past).
    hand_card_to_agent(project, "card-1", cfg=cfg, schedule="daily")

    results = tick_scheduled_jobs(cfg, now=now)
    assert len(results) == 1
    assert results[0]["status"] in ("awaiting_owner_done", "failed", "blocked")


def test_tick_with_no_jobs_file(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    results = tick_scheduled_jobs(cfg, now=datetime.now(UTC))
    assert results == []


def test_tick_with_legacy_list_file(tmp_path: Path):
    """Legacy list-shaped jobs.json must not raise AttributeError."""
    cfg = _make_cfg(tmp_path)
    (tmp_path / "jobs.json").write_text(
        json.dumps([{"id": "legacy", "schedule": "hourly"}])
    )
    now = datetime(2025, 1, 1, 8, 0, 0, tzinfo=UTC)
    results = tick_scheduled_jobs(cfg, now=now)
    # Legacy file is loaded as day_jobs; job should be due (never run).
    assert len(results) == 1

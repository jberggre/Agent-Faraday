from __future__ import annotations

from faraday_ops.improve import report as report_mod
from faraday_ops.improve.store import OpportunityStore


def test_report_is_one_page_and_claims_only_measured_outcomes(tmp_path, monkeypatch):
    monkeypatch.setattr(report_mod.config_mod, "data_dir", lambda cfg: tmp_path)
    store = OpportunityStore(tmp_path / "improve.db")
    project = tmp_path / "project"
    project.mkdir()
    improved = store.add(project, "gap", "Measured improvement", cause="improved")["id"]
    store.advance(improved, "researched", "looked at sourced evidence")
    store.advance(improved, "planned", "chose a measured option")
    store.advance(improved, "tested", "the measure improved", evidence={"before": 10, "after": 7})
    store.advance(improved, "ready", "the measure improved", evidence={"before": 10, "after": 7})

    failed = store.add(project, "gap", "Failed trial", cause="failed")["id"]
    store.advance(failed, "researched", "looked")
    store.advance(failed, "planned", "chose")
    store.advance(failed, "failed", "named check tests/test_x.py failed")

    blocked = store.add(project, "needs_owner", "Owner decision", cause="owner")["id"]
    assert store.get(blocked)["state"] == "seen"

    result = report_mod.report(
        {"data_dir": str(tmp_path)},
        kind="nightly",
        store=store,
        unlooked=[{"project": str(tmp_path / "unseen"), "reason": "time budget"}],
        cost={"seconds": 2, "tokens": 120, "gpu_seconds": 0},
    )

    assert result["page_count"] == 1
    assert "10" in result["text"] and "7" in result["text"]
    assert "Failed trial" in result["text"] and "tests/test_x.py" in result["text"]
    assert "Owner decision" in result["text"]
    assert "unseen" in result["text"] and "time budget" in result["text"]
    assert "120 estimated tokens" in result["text"] and "2 seconds" in result["text"]


def test_ready_row_with_candidates_kept_line(tmp_path, monkeypatch):
    monkeypatch.setattr(report_mod.config_mod, "data_dir", lambda cfg: tmp_path)
    store = OpportunityStore(tmp_path / "improve.db")
    project = tmp_path / "project"
    project.mkdir()
    row_id = store.add(project, "gap", "Measured improvement", cause="improved")["id"]
    store.advance(row_id, "researched", "looked at sourced evidence")
    store.advance(row_id, "planned", "chose a measured option")
    store.advance(row_id, "tested", "the measure improved", evidence={"before": 10, "after": 7})
    store.advance(
        row_id,
        "ready",
        "the measure improved",
        evidence={
            "before": 10,
            "after": 7,
            "test": "t",
            "candidates": [
                {"n": 1, "kept": False, "ok": True, "changed_lines": 5, "reason": "measured improvement"},
                {"n": 2, "kept": True, "ok": True, "changed_lines": 2, "reason": "measured improvement"},
            ],
        },
    )

    result = report_mod.report(
        {"data_dir": str(tmp_path)},
        kind="nightly",
        store=store,
    )

    improved_lines = [line for line in result["text"].splitlines() if line.startswith("- ") and "Measured improvement" in line]
    assert len(improved_lines) == 1
    assert "kept candidate 2 of 2" in improved_lines[0]


def test_failed_row_with_candidates_reasons(tmp_path, monkeypatch):
    monkeypatch.setattr(report_mod.config_mod, "data_dir", lambda cfg: tmp_path)
    store = OpportunityStore(tmp_path / "improve.db")
    project = tmp_path / "project"
    project.mkdir()
    row_id = store.add(project, "gap", "Failed trial", cause="failed")["id"]
    store.advance(row_id, "researched", "looked")
    store.advance(row_id, "planned", "chose")
    store.advance(
        row_id,
        "failed",
        "not clearly better",
        evidence={
            "candidates": [
                {"n": 1, "kept": False, "ok": False, "reason": "a check regressed"},
                {"n": 2, "kept": False, "ok": False, "reason": "not started: stop file present"},
            ],
        },
    )

    result = report_mod.report(
        {"data_dir": str(tmp_path)},
        kind="nightly",
        store=store,
    )

    failed_lines = [line for line in result["text"].splitlines() if line.startswith("- ") and "Failed trial" in line]
    assert len(failed_lines) == 1
    assert "2 candidates tried" in failed_lines[0]
    assert "candidate 1: a check regressed" in failed_lines[0]
    assert "candidate 2: not started: stop file present" in failed_lines[0]


def test_a_row_with_a_single_candidate_entry_reports_exactly_as_before(tmp_path, monkeypatch):
    monkeypatch.setattr(report_mod.config_mod, "data_dir", lambda cfg: tmp_path)
    store = OpportunityStore(tmp_path / "improve.db")
    project = tmp_path / "project"
    project.mkdir()
    row_id = store.add(project, "gap", "Measured improvement", cause="improved")["id"]
    store.advance(row_id, "researched", "looked")
    store.advance(row_id, "planned", "chose")
    evidence = {"before": 10, "after": 7, "candidates": [{"n": 1, "kept": True, "ok": True, "reason": "x"}]}
    store.advance(row_id, "tested", "the measure improved", evidence=evidence)

    text = report_mod.report({"data_dir": str(tmp_path)}, kind="nightly", store=store)["text"]

    assert "kept candidate" not in text and "candidates tried" not in text

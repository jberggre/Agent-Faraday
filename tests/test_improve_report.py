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

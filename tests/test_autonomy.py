"""The autonomy budget: cadence, break and facet coverage."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from faraday_ops import autonomy, config, goals


def cfg():
    return config.load()


def goal(slug: str, title: str, *, weight: float = 1.0, facet: str = "") -> goals.Goal:
    return goals.Goal(id=slug, title=title, line=1, weight=weight, facet=facet)


def test_the_break_escalates_then_one_clean_run_resets_it(tmp_path):
    c = cfg()
    path = tmp_path / "autonomy.json"
    moment = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)

    first = autonomy.record_run(c, duration_s=10, over_budget=True, now=moment, path=path)
    assert first["streak"] == 1
    assert autonomy.gate(c, now=moment + timedelta(minutes=29), path=path)["allowed"] is False

    second = autonomy.record_run(
        c, duration_s=10, over_budget=True, now=moment + timedelta(minutes=30), path=path
    )
    assert second["streak"] == 2
    assert autonomy.gate(
        c, now=moment + timedelta(minutes=30, seconds=1800), path=path
    )["allowed"] is False

    clean = autonomy.record_run(
        c, duration_s=10, now=moment + timedelta(hours=3), path=path
    )
    assert clean["streak"] == 0
    assert autonomy.gate(
        c, now=moment + timedelta(hours=3, seconds=1801), path=path
    )["allowed"] is True


def test_quiet_hours_block_planning(monkeypatch):
    c = config.load()
    c["daemon"]["autonomy"]["quiet_hours"] = ["23:00-06:00"]
    c.setdefault("system", {})["timezone"] = "UTC"  # local time; this test pins the zone
    assert autonomy.quiet_now(c, datetime(2026, 11, 26, 2, 0, tzinfo=UTC)) == "23:00-06:00"
    assert autonomy.quiet_now(c, datetime(2026, 11, 26, 12, 0, tzinfo=UTC)) == ""

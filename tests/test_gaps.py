"""The gap scan: every candidate cites a row this repository actually contains."""
from __future__ import annotations

import json
import sqlite3

from faraday_ops import gaps

import pytest

# These tests exercise the default data directory, so the suite-wide per-test one is not applied.
pytestmark = pytest.mark.uses_default_data_dir


def make_root(tmp_path):
    root = tmp_path / "repo"
    (root / "faraday_ops").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "docs").mkdir()
    (root / "config").mkdir()
    (root / "faraday_ops" / "a.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "tests" / "test_b.py").write_text("def test_b():\n    assert True\n", encoding="utf-8")
    (root / "README.md").write_text(
        "# x\n\n| hud | `[planned]` |\n", encoding="utf-8"
    )
    (root / "config" / "agents.yaml").write_text(
        "agents:\n  sentinel:\n    requires:\n      - edge/edge_sentinel.py\n",
        encoding="utf-8",
    )
    return root


def make_cfg(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "autonomy.jsonl").write_text(
        json.dumps({"action": "no_handler", "ok": False}) + "\n", encoding="utf-8"
    )
    return {"storage": {"sqlite_path": str(data / "knowledge.db")}, "offload": {"enabled": False}}


def test_a_module_without_its_own_test_is_a_build_candidate(tmp_path):
    root = make_root(tmp_path)
    payload = gaps.scan(make_cfg(tmp_path), root=root)

    assert "a" in payload["findings"]["untested_modules"]
    candidate = next(item for item in payload["candidates"] if item["id"] == "GAP-TESTS-a")
    assert candidate["class"] == "build"
    assert candidate["files"] == ["tests/test_a.py"]
    assert candidate["acceptance"][0][:3] == ["python", "-m", "pytest"]


def test_a_planned_marker_is_an_owner_decision_not_a_patch(tmp_path):
    root = make_root(tmp_path)
    payload = gaps.scan(make_cfg(tmp_path), root=root)

    planned = next(item for item in payload["candidates"] if item["id"] == "GAP-PLANNED-readme-md")
    assert planned["class"] == "plan_only"
    assert planned["acceptance"] == []
    assert planned["blocked_reason"]


def test_a_missing_roster_module_is_plan_only(tmp_path):
    root = make_root(tmp_path)
    payload = gaps.scan(make_cfg(tmp_path), root=root)

    missing = next(item for item in payload["candidates"] if item["id"] == "GAP-ROSTER-sentinel")
    assert missing["class"] == "plan_only"
    assert "edge/edge_sentinel.py" in missing["evidence"]


def test_an_autonomy_error_becomes_a_diagnosis_item(tmp_path):
    root = make_root(tmp_path)
    payload = gaps.scan(make_cfg(tmp_path), root=root)

    assert payload["counts"]["autonomy_errors"] == 1
    assert any(item["id"] == "GAP-AUTONOMY-no-handler" for item in payload["candidates"])


def test_a_guard_refusal_is_not_counted_as_a_fault(tmp_path):
    """`desk busy` is the rails working, not a defect to diagnose."""
    cfg = make_cfg(tmp_path)
    (tmp_path / "data" / "autonomy.jsonl").write_text(
        json.dumps({"action": "no_handler", "ok": False})
        + "\n"
        + json.dumps(
            {
                "at": "2026-11-24T20:10:01+00:00",
                "job": "plan:next",
                "ok": False,
                "reason": "desk busy: desk in use (idle 0s)",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    payload = gaps.scan(cfg, root=make_root(tmp_path))
    autonomy = payload["findings"]["autonomy"]

    assert autonomy["errors"] == {"no_handler": 1}
    assert sum(autonomy["refusals"].values()) == 1
    assert payload["counts"]["autonomy_errors"] == 1
    assert payload["counts"]["autonomy_refusals"] == 1
    ids = [item["id"] for item in payload["candidates"]]
    assert not any("desk-busy" in item for item in ids)


def test_a_pre_fix_line_is_reported_in_its_own_class(tmp_path):
    """A back-filled line keeps its recovered action and is not a current fault."""
    cfg = make_cfg(tmp_path)
    (tmp_path / "data" / "autonomy.jsonl").write_text(
        json.dumps(
            {
                "at": "2026-11-24T00:46:18+00:00",
                "kind": "repl-turn",
                "ok": False,
                "attribution": "pre-fix back-fill: action from the line's own kind",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    payload = gaps.scan(cfg, root=make_root(tmp_path))
    autonomy = payload["findings"]["autonomy"]

    assert autonomy["errors"] == {}
    assert autonomy["pre_fix"]["by_action"] == {"repl-turn": 1}
    assert "pre-fix" in autonomy["pre_fix"]["disposition"]
    assert payload["counts"]["autonomy_errors"] == 0
    assert payload["counts"]["autonomy_pre_fix"] == 1


def test_a_legacy_unattributed_line_has_a_stated_disposition(tmp_path):
    """A pre-fix line is reported as unattributed, never as an unnamed fault."""
    cfg = make_cfg(tmp_path)
    (tmp_path / "data" / "autonomy.jsonl").write_text(
        json.dumps({"at": "2026-11-24T00:46:18+00:00", "ok": False}) + "\n",
        encoding="utf-8",
    )

    payload = gaps.scan(cfg, root=make_root(tmp_path))
    autonomy = payload["findings"]["autonomy"]

    assert autonomy["errors"] == {}
    assert autonomy["unattributed"]["count"] == 1
    assert "pre-fix" in autonomy["unattributed"]["disposition"]
    assert payload["counts"]["autonomy_errors"] == 0
    assert payload["counts"]["autonomy_unattributed"] == 1
    assert not any(
        item["id"].startswith("GAP-AUTONOMY") for item in payload["candidates"]
    )


def test_a_gate_failure_becomes_a_plan_only_candidate(tmp_path):
    root = make_root(tmp_path)
    cfg = make_cfg(tmp_path)
    connection = sqlite3.connect(cfg["storage"]["sqlite_path"])
    connection.execute("CREATE TABLE verification_logs (language TEXT, model TEXT, passed INTEGER)")
    connection.executemany(
        "INSERT INTO verification_logs VALUES (?, ?, ?)",
        [("python", "m", 1), ("python", "m", 0), ("python", "m", 0)],
    )
    connection.commit()
    connection.close()

    payload = gaps.scan(cfg, root=root)

    assert payload["counts"]["gate_rows"] == 3
    candidate = next(
        item for item in payload["candidates"] if item["id"] == "GAP-GATE-python-m"
    )
    assert candidate["class"] == "plan_only"
    assert "2 failed" in candidate["why"]


def test_a_failing_provider_becomes_a_plan_only_candidate(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    monkeypatch.setattr(
        gaps.offload_mod,
        "scoreboard",
        lambda cfg, days=7: {
            "providers": {
                "gemini": {"runs": 4, "ok": 1, "blocked": 2, "timed_out": 1},
            },
            "total": {},
        },
    )

    payload = gaps.scan(make_cfg(tmp_path), root=root)

    candidate = next(
        item for item in payload["candidates"] if item["id"] == "GAP-OFFLOAD-gemini"
    )
    assert candidate["class"] == "plan_only"
    assert "3 of 4" in candidate["why"]


def test_an_absent_database_is_unmeasured_not_zero(tmp_path):
    root = make_root(tmp_path)
    payload = gaps.scan(make_cfg(tmp_path), root=root)

    assert payload["findings"]["verification"]["measured"] is False
    assert payload["counts"]["gate_rows"] is None


def test_scan_is_deterministic_and_every_candidate_cites_evidence(tmp_path):
    root = make_root(tmp_path)
    cfg = make_cfg(tmp_path)

    first = gaps.scan(cfg, root=root)
    second = gaps.scan(cfg, root=root)

    assert first["candidates"] == second["candidates"]
    assert first["counts"] == second["counts"]
    assert all(item["evidence"].strip() for item in first["candidates"])
    assert all(item["why"].strip() for item in first["candidates"])


def test_the_backlog_is_readable_and_ranked(tmp_path):
    root = make_root(tmp_path)
    payload = gaps.scan(make_cfg(tmp_path), root=root)
    scores = [item["score"] for item in payload["candidates"]]
    assert scores == sorted(scores, reverse=True)

    markdown = gaps.render_backlog(payload)
    assert "# Self-build backlog" in markdown
    assert "GAP-TESTS-a" in markdown

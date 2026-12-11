"""Tests for tools/plan_report.py: reading PLAN-RESULTS.md lines back into numbers.

Every test writes only under tmp_path and must pass when run twice in a row.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "tools" / "plan_report.py"

spec = importlib.util.spec_from_file_location("plan_report", SCRIPT)
plan_report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plan_report)


def test_an_ok_line_with_gates_and_a_rescue():
    line = (
        "- O2 Move the env helpers: ok after 1 try, commit 0964f85; "
        "weak-red ok, intact ok, flaky ok, lint ok ok, skipped ok, in-scope ok; "
        "the run ended with exit 1 but the check and gates passed"
    )
    result = plan_report.parse_line(line)
    assert result is not None
    assert result["step"] == "O2"
    assert result["outcome"] == "ok"
    assert result["tries"] == 1
    assert result["commit"] == "0964f85"
    assert result["gated"] is True
    assert result["rescued"] is True
    assert result["no_changes"] is False


def test_a_title_with_a_colon():
    line = "- W12 Item 11: fix the reader: ok after 2 tries, no changes"
    result = plan_report.parse_line(line)
    assert result is not None
    assert result["title"] == "Item 11: fix the reader"
    assert result["tries"] == 2
    assert result["no_changes"] is True
    assert result["commit"] is None
    assert result["gated"] is False


def test_a_gate_failure():
    line = "- S3 Hollow: failed after 3 tries (gates: red=stale-or-hollow, scope=out-of-scope)"
    result = plan_report.parse_line(line)
    assert result is not None
    assert result["outcome"] == "failed"
    assert result["tries"] == 3
    assert result["failed_gates"] == ["red", "scope"]
    assert result["gated"] is True


def test_a_stop_and_a_merge_failure():
    stop = plan_report.parse_line("- E5 Guard: stopped, approval it cannot give (exit 2)")
    assert stop is not None
    assert stop["outcome"] == "stopped"
    assert stop["reason"] == "approval it cannot give (exit 2)"

    conflict = plan_report.parse_line("- A1 Merge: conflict, merge refused: x.py")
    assert conflict is not None
    assert conflict["outcome"] == "conflict"

    failed = plan_report.parse_line("- A2 Merge: failed, merge refused: x.py")
    assert failed is not None
    assert failed["outcome"] == "failed"


def test_other_lines_are_ignored():
    assert plan_report.parse_line("") is None
    assert plan_report.parse_line("# Plan results") is None
    assert plan_report.parse_line("- a bullet with no outcome") is None


def test_the_last_line_for_a_step_counts(tmp_path: Path):
    folder = tmp_path / "round1"
    folder.mkdir()
    results = folder / "PLAN-RESULTS.md"
    results.write_text(
        "\n".join(
            [
                "- K5 First: failed after 3 tries (last exit 1)",
                "- K5 First: ok after 1 try, commit abc1234",
                "- K6 Second: ok after 2 tries, no changes",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    parsed = plan_report.read(results)
    assert len(parsed) == 3
    assert all(row["plan"] == "round1" for row in parsed)

    summary = plan_report.summarise(parsed)
    assert summary["steps"] == 2
    assert summary["lines"] == 3
    assert summary["ok"] == 2
    assert summary["ok_first_try"] == 1
    assert summary["ok_after_retry"] == 1
    assert summary["failed"] == 0


def test_main_prints_json_and_refuses_no_files(tmp_path: Path, capsys):
    folder = tmp_path / "round1"
    folder.mkdir()
    results = folder / "PLAN-RESULTS.md"
    results.write_text(
        "\n".join(
            [
                "- K5 First: failed after 3 tries (last exit 1)",
                "- K5 First: ok after 1 try, commit abc1234",
                "- K6 Second: ok after 2 tries, no changes",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    assert plan_report.main([str(results), "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["steps"] == 2

    assert plan_report.main([str(tmp_path / "missing.md")]) == 2
    assert capsys.readouterr().err.strip() != ""

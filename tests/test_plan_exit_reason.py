"""Tests for exit-2 reason reporting in planrun."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from faraday_ops import headless, planrun


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_plan(tmp_path: Path) -> Path:
    plan = tmp_path / "plan.md"
    plan.write_text(
        "## A1. First thing\n"
        "Do the first.\n"
    )
    return plan


# ---------------------------------------------------------------------------
# headless_runner tests
# ---------------------------------------------------------------------------

def test_headless_runner_remembers_the_last_faraday_line(monkeypatch, capsys):
    """headless_runner captures the last [faraday] line as last_reason."""

    def fake_run_headless(*args, **kwargs):
        print("noise", file=sys.stderr)
        print("[faraday] the check is longer than 500 characters", file=sys.stderr)
        return 2

    monkeypatch.setattr(headless, "run_headless", fake_run_headless)

    runner = planrun.headless_runner({})
    code = runner("prompt", Path("/tmp"), "check")

    assert code == 2
    assert runner.last_reason == "the check is longer than 500 characters"

    captured = capsys.readouterr()
    assert "noise" in captured.err
    assert "[faraday] the check is longer than 500 characters" in captured.err


def test_last_reason_is_reset_each_call(monkeypatch):
    """last_reason is reset to '' at the start of each call."""
    call_count = [0]

    def fake_run_headless(*args, **kwargs):
        call_count[0] += 1
        if call_count[0] == 1:
            print("[faraday] first reason", file=sys.stderr)
        # second call prints nothing
        return 2

    monkeypatch.setattr(headless, "run_headless", fake_run_headless)

    runner = planrun.headless_runner({})

    # First call
    runner("p", Path("/tmp"), "c")
    assert runner.last_reason == "first reason"

    # Second call — no [faraday] line printed
    runner("p", Path("/tmp"), "c")
    assert runner.last_reason == ""


# ---------------------------------------------------------------------------
# run_plan tests
# ---------------------------------------------------------------------------

def test_run_plan_writes_the_reason(tmp_path: Path):
    """When the runner has last_reason, the results line includes it."""
    plan = make_plan(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    class FakeRunner:
        last_reason = "folder is outside the allowed roots"

        def __call__(self, prompt, ws, until):
            return 2

    runner = FakeRunner()
    results = planrun.run_plan(plan, workspace, runner=runner, commit=lambda w, t: "")

    assert len(results) == 1
    assert results[0].status == "stopped"
    assert "folder is outside the allowed roots" in results[0].note

    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    assert "- A1 First thing: stopped (exit 2): folder is outside the allowed roots" in lines[0]


def test_run_plan_without_a_reason_keeps_the_old_line(tmp_path: Path):
    """When the runner has no last_reason (or it is empty), the old line is used."""
    plan = make_plan(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    runner, _ = _fake_runner([2])
    results = planrun.run_plan(plan, workspace, runner=runner, commit=lambda w, t: "")

    assert len(results) == 1
    assert results[0].status == "stopped"

    results_file = plan.parent / "PLAN-RESULTS.md"
    lines = results_file.read_text().strip().splitlines()
    assert "- A1 First thing: stopped, approval it cannot give (exit 2)" in lines[0]


def _fake_runner(codes: list[int]):
    """Return (runner, calls) where runner pops the next exit code."""
    idx = [0]
    calls: list = []

    def runner(prompt, workspace, until=""):
        code = codes[idx[0]]
        idx[0] += 1
        calls.append((prompt, workspace, until))
        return code

    return runner, calls

def test_the_reason_survives_when_the_run_raises(monkeypatch, capsys):
    """The line goes to the real stderr as it is written, so an exception does not lose it."""
    from faraday_ops import headless

    def fake_run_headless(*_a, **_k):
        print("[faraday] the model is not available", file=sys.stderr)
        raise RuntimeError("boom")

    monkeypatch.setattr(headless, "run_headless", fake_run_headless)
    runner = planrun.headless_runner({})
    with pytest.raises(RuntimeError):
        runner("p", Path("."), "")
    assert runner.last_reason == "the model is not available"
    assert "[faraday] the model is not available" in capsys.readouterr().err

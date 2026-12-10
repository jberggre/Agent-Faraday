"""Tests for the `faraday plan run` command."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import cli, headless, planrun


def test_plan_run_parses_with_defaults() -> None:
    args = cli.build_parser().parse_args(["plan", "run", "p.md", "--workspace", "w"])
    assert args.command == "plan"
    assert args.plan_action == "run"
    assert args.plan == "p.md"
    assert args.workspace == "w"
    assert args.until == ""
    assert args.tries == 3


def test_tries_must_be_at_least_one() -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["plan", "run", "p.md", "--workspace", "w", "--tries", "0"])


def test_until_and_tries_are_passed_on(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[tuple] = []
    recorded_kwargs: dict = {}

    def _recorder(plan, workspace, *, until="", tries=3, runner=None, commit=None, gates=None, precheck=None, check=None):
        recorded.append((plan, workspace))
        recorded_kwargs["until"] = until
        recorded_kwargs["tries"] = tries
        return [planrun.Result("A1", "T", "ok", 1, "abc", "")]

    monkeypatch.setattr(planrun, "run_plan", _recorder)
    args = cli.build_parser().parse_args(
        ["plan", "run", "p.md", "--workspace", "w", "--until", "pytest -q", "--tries", "2"]
    )
    code = cli.cmd_plan({}, args)
    assert code == 0
    assert recorded_kwargs["until"] == "pytest -q"
    assert recorded_kwargs["tries"] == 2
    assert recorded[0][0] == Path("p.md")
    assert recorded[0][1] == Path("w")


def test_exit_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    def _failed(*_a, **_kw):
        return [planrun.Result("A1", "T", "failed", 3, "", "")]

    def _stopped(*_a, **_kw):
        return [planrun.Result("A1", "T", "stopped", 1, "", "")]

    monkeypatch.setattr(planrun, "run_plan", _failed)
    args = cli.build_parser().parse_args(["plan", "run", "p.md", "--workspace", "w"])
    assert cli.cmd_plan({}, args) == 1

    monkeypatch.setattr(planrun, "run_plan", _stopped)
    assert cli.cmd_plan({}, args) == 2


def test_the_default_runner_uses_the_headless_run(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder: dict = {}

    def _recorder(cfg, prompt, workspace, **kwargs):
        recorder["prompt"] = prompt
        recorder["workspace"] = str(workspace)
        recorder["until"] = kwargs["until"]
        recorder["approve"] = kwargs["approve"]
        return 0

    monkeypatch.setattr(headless, "run_headless", _recorder)
    runner = planrun.headless_runner({})
    assert runner("do it", Path("w"), "pytest -q") == 0
    assert recorder["prompt"] == "do it"
    assert recorder["workspace"] == str(Path("w"))
    assert recorder["until"] == "pytest -q"
    assert recorder["approve"] == "sandboxed"


def test_plan_is_a_command() -> None:
    assert "plan" in cli._COMMANDS


def test_missing_plan_file_exits_1_cleanly(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "missing-plan.md"
    ws = tmp_path / "ws"
    ws.mkdir()
    args = cli.build_parser().parse_args(["plan", "run", str(missing), "--workspace", str(ws)])
    code = cli.cmd_plan({}, args)
    captured = capsys.readouterr()
    assert code == 1
    assert "plan file not found" in captured.err

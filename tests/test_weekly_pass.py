"""The weekly pass is the plan's last package: one owner, read-only by default.

The pre-package tree took the raw sprint lease, unloaded the resident model, and
only then discovered it had no benchmark to score against. These tests fail
against that tree because `weekly` never called the GPU owner and the bare CLI
always ran a pass.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from faraday_ops import cli, gpu, weekly

CFG = {
    "weekly_heavy": {
        "enabled": True,
        "min_days_between": 7,
        "budget_minutes": 40,
        "need_mb": 9000,
    },
    "benchmark": {"runs_dir": "benchmark"},
}


def _args(**overrides) -> SimpleNamespace:
    values = {"status": False, "dry_run": False, "force": False, "live": False}
    values.update(overrides)
    return SimpleNamespace(**values)


def test_a_pass_without_a_live_runner_refuses_before_touching_the_card(
    tmp_path, monkeypatch
) -> None:
    touched: list[str] = []

    def tripwire(name):
        def fail(*args, **kwargs):
            touched.append(name)
            raise AssertionError(f"{name} was called")

        return fail

    monkeypatch.setattr(weekly, "baseline", lambda cfg: {"ok": True, "runs": 1})
    monkeypatch.setattr(weekly.gpu_mod, "acquire", tripwire("gpu.acquire"))
    monkeypatch.setattr(weekly.sprint_mod, "acquire", tripwire("sprint.acquire"))
    monkeypatch.setattr(weekly.sprint_mod, "unload_model", tripwire("sprint.unload_model"))

    result = weekly.run(CFG, state_file=tmp_path / "weekly.json")

    assert result["ok"] is False
    assert "--live" in result["reason"]
    assert touched == []
    assert not (tmp_path / "weekly.json").exists()


def test_the_pass_acquires_through_the_single_gpu_owner(tmp_path, monkeypatch) -> None:
    calls: dict = {}

    class FakeSession:
        def release(self):
            calls["released"] = True
            return {"ok": True, "released": True, "unloaded": ["builder"], "restored": ["builder"]}

    def acquire(cfg, owner, **kwargs):
        calls["acquire"] = (cfg, owner, kwargs)
        return FakeSession()

    monkeypatch.setattr(weekly, "baseline", lambda cfg: {"ok": True, "runs": 1})
    monkeypatch.setattr(weekly, "shadow", lambda cfg: {"ok": True, "trajectories": 2})
    monkeypatch.setattr(weekly.gpu_mod, "acquire", acquire)
    monkeypatch.setattr(
        weekly.sprint_mod,
        "acquire",
        lambda *args, **kwargs: pytest.fail("the raw sprint lease was taken"),
    )

    result = weekly.run(
        CFG,
        state_file=tmp_path / "weekly.json",
        bench_runner=lambda payload: {"ok": True, "score": 0.5},
    )

    assert result["ok"] is True, result
    assert calls["acquire"][1] == "weekly"
    assert calls["acquire"][2]["need_mb"] == 9000.0
    assert calls["acquire"][2]["ttl_s"] == 40 * 60.0
    assert calls["released"] is True


def test_a_gpu_refusal_is_a_reason_not_a_traceback(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(weekly, "baseline", lambda cfg: {"ok": True, "runs": 1})
    monkeypatch.setattr(
        weekly.gpu_mod,
        "acquire",
        lambda cfg, owner, **kwargs: (_ for _ in ()).throw(
            gpu.GpuRefused("weekly: GPU already at 79 C, ceiling 78 C")
        ),
    )
    result = weekly.run(
        CFG,
        state_file=tmp_path / "weekly.json",
        bench_runner=lambda payload: {"ok": True},
    )
    assert result["ok"] is False
    assert "79 C" in result["reason"]


def test_the_bare_cli_is_read_only_and_live_is_the_explicit_run(
    monkeypatch, capsys
) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        weekly, "status", lambda cfg: calls.append(("status", {})) or {"ok": True}
    )
    monkeypatch.setattr(
        weekly,
        "run",
        lambda cfg, **kwargs: calls.append(("run", kwargs)) or {"ok": True},
    )

    assert cli.cmd_weekly(CFG, _args()) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "read-only"
    assert calls == [("status", {})]

    calls.clear()
    assert cli.cmd_weekly(CFG, _args(dry_run=True)) == 0
    assert calls == [("run", {"dry_run": True, "force": False})]
    capsys.readouterr()

    calls.clear()
    assert cli.cmd_weekly(CFG, _args(live=True)) == 0
    assert calls == [("run", {"live": True, "force": False})]
    capsys.readouterr()

    calls.clear()
    assert cli.cmd_weekly(CFG, _args(live=True, force=True)) == 0
    assert calls == [("run", {"live": True, "force": True})]
    capsys.readouterr()

    calls.clear()
    assert cli.cmd_weekly(CFG, _args(force=True)) == 1
    assert calls == []
    assert "--live" in json.loads(capsys.readouterr().out)["reason"]


def test_the_trajectory_archive_defaults_to_the_data_directory(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(weekly.config_mod, "data_dir", lambda cfg: tmp_path)
    result = weekly.trajectories({})
    assert result["path"] == str(tmp_path / "trajectories")


def test_a_relative_trajectory_directory_resolves_against_the_checkout() -> None:
    result = weekly.trajectories({"daemon": {"trajectories_dir": "state/trajectories"}})
    assert result["path"] == str(weekly.config_mod.REPO_ROOT / "state/trajectories")


def test_a_dry_run_reports_a_missing_baseline_instead_of_refusing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(weekly, "baseline", lambda cfg: {"ok": False, "reason": "none"})
    monkeypatch.setattr(weekly, "shadow", lambda cfg: {"ok": True, "order": []})
    result = weekly.run(CFG, dry_run=True, state_file=tmp_path / "weekly.json")
    assert result["ok"] is True, result
    assert result["baseline"]["ok"] is False


def test_the_first_live_pass_records_the_baseline_it_needs(tmp_path, monkeypatch) -> None:
    """`--live` is how the first run is created; refusing it deadlocks the pass."""

    class FakeSession:
        def release(self):
            return {"ok": True, "released": True, "unloaded": [], "restored": []}

    monkeypatch.setattr(weekly, "baseline", lambda cfg: {"ok": False, "reason": "none"})
    monkeypatch.setattr(weekly, "shadow", lambda cfg: {"ok": True, "order": []})
    monkeypatch.setattr(weekly, "_journal", lambda cfg, record: None)
    monkeypatch.setattr(weekly.benchmark_mod, "tasks_path", lambda cfg: tmp_path / "tasks.json")
    monkeypatch.setattr(weekly.benchmark_mod, "load_tasks", lambda path: [])
    monkeypatch.setattr(
        weekly.benchmark_mod, "run", lambda cfg, tasks=None: {"ok": True, "score": 0.25}
    )
    monkeypatch.setattr(weekly.benchmark_mod, "save", lambda cfg, report: tmp_path / "run.json")
    monkeypatch.setattr(
        weekly.gpu_mod, "acquire", lambda cfg, owner, **kwargs: FakeSession()
    )

    state = tmp_path / "weekly.json"
    result = weekly.run(
        CFG,
        live=True,
        state_file=state,
        skill_runner=lambda payload: pytest.fail("no baseline to compare a skill change to"),
    )

    assert result["ok"] is True, result
    assert state.exists()
    skills = next(step for step in result["steps"] if step["step"] == "skills")
    assert "first pass" in skills["result"]["reason"]

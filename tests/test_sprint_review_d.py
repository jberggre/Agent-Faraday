"""Sprint review findings (2026-11-26, area D)."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from faraday_ops import autonomy, budget, config, sprint

MOMENT = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)
COOL = budget.GpuSample(util_pct=85, temp_c=55, measured=True)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    return tmp_path


def cfg(tmp_path):
    base = config.load()
    node = base.setdefault("daemon", {})
    node["sprints_enabled"] = True
    node["lease_file"] = str(tmp_path / "gpu.lease")
    return base


def eligible_job():
    return {"id": "goal:test", "title": "a bounded task", "kind": "goal_gap", "hygiene": "test"}


# D8 ---------------------------------------------------------------------
@pytest.mark.parametrize("rule", sprint.PROTECTED)
def test_every_protected_path_is_refused_under_a_wide_allowlist(tmp_path, rule):
    base = cfg(tmp_path)
    base["daemon"]["sprint"]["writable"] = [""]
    path = rule + "inner/file" if rule.endswith("/") else rule

    for candidate in (path, "./" + path):
        okay, why = sprint.may_write(base, candidate)
        assert okay is False, candidate
        assert "Tier 4" in why


# D9 ---------------------------------------------------------------------
def test_a_skip_that_aborted_a_sprint_does_not_cancel_the_next(tmp_path):
    def dispatch(cfg, job, ctx):
        sprint.queue_mod.journal_path(cfg).parent.joinpath(sprint.SKIP_NAME).write_text("x")
        ctx.step("the next step")
        return {"outcome": "needs_owner"}

    result = sprint.run_sprint(
        cfg(tmp_path),
        eligible_job(),
        now=MOMENT,
        dispatch=dispatch,
        presence_check=lambda **kwargs: {"busy": False, "reason": ""},
        sample=COOL,
        unload=lambda *a, **k: {"ok": True},
        journal_path_override=tmp_path / "a.jsonl",
        run_path_override=tmp_path / "run.json",
        checkpoint_override=tmp_path / "checkpoint.json",
    )

    assert result["outcome"] == "blocked"
    assert "skip" in result["reason"]
    assert sprint.skip_requested(cfg(tmp_path)) is False


# D12 --------------------------------------------------------------------
def test_supervised_job_and_result_files_are_per_run(tmp_path):
    seen: list = []

    def launcher(command, timeout_s, result_path):
        job_file = command[command.index("--job-file") + 1]
        seen.append((job_file, str(result_path)))
        result_path.write_text(json.dumps({"ok": True, "outcome": "needs_owner"}), encoding="utf-8")
        return {"ok": True, "returncode": 0, "stdout": "", "stderr": ""}

    sprint.run_supervised(
        cfg(tmp_path),
        eligible_job(),
        launcher=launcher,
        now=MOMENT,
        journal_path_override=tmp_path / "a.jsonl",
        run_path_override=tmp_path / "run.json",
    )

    job_file, result_file = seen[0]
    run_id = MOMENT.strftime("%Y%m%d-%H%M%S")
    assert run_id in job_file
    assert run_id in result_file
    assert not (tmp_path / "data" / "sprint_result.json").exists()


# D13 --------------------------------------------------------------------
def test_sprint_worktrees_have_their_own_root(tmp_path):
    root = sprint.worktree_root(cfg(tmp_path))
    assert root.parts[-2:] == (".worktrees", "sprint")


def test_prune_removes_only_sprint_branches(tmp_path, monkeypatch):
    root = tmp_path / "wt"
    for name in ("auto", "night", "loose"):
        (root / name).mkdir(parents=True)
    listing = (
        f"worktree {root / 'auto'}\nHEAD 1\nbranch refs/heads/faraday/auto-20261101\n\n"
        f"worktree {root / 'night'}\nHEAD 2\nbranch refs/heads/self-build/night-2026-11-01\n\n"
    )
    removed: list[str] = []

    def fake_git(args, cwd=None):
        if args[:2] == ["worktree", "list"]:
            return {"ok": True, "stdout": listing, "reason": "", "returncode": 0}
        if args[:2] == ["worktree", "remove"]:
            removed.append(args[-1])
            return {"ok": True, "stdout": "", "reason": "", "returncode": 0}
        raise AssertionError(args)

    monkeypatch.setattr(sprint, "worktree_root", lambda cfg: root)
    monkeypatch.setattr(sprint, "git", fake_git)

    outcome = sprint.prune_worktrees(cfg(tmp_path), keep=0, older_than_days=0)

    assert removed == [str(root / "auto")]
    assert outcome["removed"] == ["auto"]


# D14 --------------------------------------------------------------------
def test_a_monitor_beat_survives_a_heartbeat_write_failure(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("No space left on device")

    monkeypatch.setattr(sprint, "write_heartbeat", broken)
    monitor = sprint._SprintMonitor(
        cfg=cfg(tmp_path),
        ctx=SimpleNamespace(lease_path=None, gpu_minutes=0.0, run_id="r"),
        job=eligible_job(),
        run_path=tmp_path / "run.json",
        interval=1.0,
        sampler=lambda: COOL,
        record=lambda cfg, sample=None, seconds=None: {"minutes": 2.0},
        started_at=MOMENT.isoformat(),
    )

    monitor.beat()

    assert any("No space left" in error for error in monitor.errors)


# D15 --------------------------------------------------------------------
def test_quiet_hours_are_the_owners_local_time(tmp_path):
    base = cfg(tmp_path)
    base.setdefault("system", {})["timezone"] = "Etc/GMT+7"
    base["daemon"].setdefault("autonomy", {})["quiet_hours"] = ["23:30-06:30"]
    # 07:00 UTC is 00:00 at UTC-7: quiet there, not in UTC.
    assert autonomy.quiet_now(base, datetime(2026, 11, 26, 7, 0, tzinfo=UTC)) == "23:30-06:30"
    # 01:00 UTC is 18:00 at UTC-7: not quiet.
    assert autonomy.quiet_now(base, datetime(2026, 11, 26, 1, 0, tzinfo=UTC)) == ""


def test_quiet_hours_hold_every_sprint_not_only_planning(tmp_path, monkeypatch):
    base = cfg(tmp_path)
    base.setdefault("system", {})["timezone"] = "UTC"
    base["daemon"].setdefault("autonomy", {})["quiet_hours"] = ["08:00-10:00"]
    monkeypatch.setattr(
        sprint, "candidate_jobs", lambda *a, **k: {"ok": True, "top": eligible_job()}
    )
    ran: list = []

    result = sprint.maybe_run(
        base, {}, now=MOMENT, runner=lambda *a, **k: ran.append(1) or {}, blocking=True
    )

    assert result["ran"] is False
    assert "quiet hours" in result["reason"]
    assert ran == []


def test_a_finished_run_records_its_temperature_and_completion_time(tmp_path, monkeypatch):
    base = cfg(tmp_path)
    base["daemon"].setdefault("autonomy", {})["quiet_hours"] = []
    monkeypatch.setattr(
        sprint, "candidate_jobs", lambda *a, **k: {"ok": True, "top": eligible_job()}
    )
    recorded: dict = {}
    monkeypatch.setattr(
        sprint.autonomy_mod, "record_run", lambda cfg, **kwargs: recorded.update(kwargs)
    )

    sprint.maybe_run(
        base,
        {},
        now=MOMENT,
        runner=lambda *a, **k: {"outcome": "needs_owner"},
        blocking=True,
        temp_reader=lambda: 81.0,
    )

    assert recorded["temp_c"] == 81.0
    assert recorded["now"] > MOMENT

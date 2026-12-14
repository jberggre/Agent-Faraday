"""G1: Per-worker worktrees, scoped commits (never add-all), boss merge, and autopilot hourly cap."""
from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from faraday_ops import needs_owner, planrun
from tests.conftest import repo_config_file
from faraday_ops.plan_workers import (
    boss_merge_worker,
    can_start_worker_run,
    create_worker_worktree,
    record_worker_run,
    scoped_git_commit,
    snapshot_dirty_paths,
)
from faraday_ops.workbench.settings import FIELDS


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "owner@example.com")
    _git(path, "config", "user.name", "Owner")
    (path / "app.py").write_text("line1\nline2\n", encoding="utf-8")
    _git(path, "add", "app.py")
    _git(path, "commit", "-m", "Initial commit")
    return path


def test_scoped_git_commit_never_sweeps_unrelated_or_preexisting_files(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    # Pre-existing unrelated dirty file and untracked scratch file (including uppercase M/R/A/S prefix)
    (repo / "unrelated.txt").write_text("keep me unstaged\n", encoding="utf-8")
    (repo / "README.md").write_text("untracked readme\n", encoding="utf-8")
    baseline = snapshot_dirty_paths(repo)
    assert "unrelated.txt" in baseline
    assert "README.md" in baseline

    # Step touches only feature.py and Makefile
    (repo / "feature.py").write_text("print('hi')\n", encoding="utf-8")
    (repo / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
    sha = scoped_git_commit(repo, "Add feature", baseline_status=baseline)
    assert sha

    committed = sorted(_git(repo, "show", "--name-only", "--pretty=format:", sha).splitlines())
    assert committed == ["Makefile", "feature.py"]
    assert "unrelated.txt" in snapshot_dirty_paths(repo)
    assert "README.md" in snapshot_dirty_paths(repo)

    # Explicit allowed_paths ignores other new files too
    (repo / "allowed.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "extra.py").write_text("y = 2\n", encoding="utf-8")
    sha2 = scoped_git_commit(repo, "Add allowed only", allowed_paths=["allowed.py"])
    assert sha2
    committed2 = _git(repo, "show", "--name-only", "--pretty=format:", sha2).splitlines()
    assert committed2 == ["allowed.py"]
    assert "extra.py" in snapshot_dirty_paths(repo)


def test_worker_worktree_and_boss_merge_succeeds_after_verify(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    wt_root = tmp_path / "workers"
    worker = create_worker_worktree(repo, "G1-step", worktrees_root=wt_root)
    assert worker.path.is_dir()
    assert worker.branch.startswith("faraday/worker-")

    (worker.path / "module.py").write_text("VALUE = 42\n", encoding="utf-8")
    sha = scoped_git_commit(worker.path, "Worker adds module", allowed_paths=["module.py"])
    assert sha

    # Failing verify leaves main untouched
    fail_res = boss_merge_worker(
        repo,
        worker,
        verify=lambda p: (False, "tests failed"),
    )
    assert fail_res.merged is False
    assert fail_res.reason == "verification_failed"
    assert not (repo / "module.py").exists()

    # Passing verify merges into main cleanly
    ok_res = boss_merge_worker(
        repo,
        worker,
        verify=lambda p: ((p / "module.py").exists(), "ok"),
    )
    assert ok_res.merged is True
    assert ok_res.commit
    assert (repo / "module.py").read_text(encoding="utf-8") == "VALUE = 42\n"


def test_boss_merge_conflict_aborts_leaves_main_untouched_and_records_needs_owner(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    wt_root = tmp_path / "workers"
    cfg = {"paths": {"data_dir": str(tmp_path / "data")}}
    (tmp_path / "data").mkdir()

    worker = create_worker_worktree(repo, "conflict-step", worktrees_root=wt_root)
    # Divergent edit on worker
    (worker.path / "app.py").write_text("worker-line1\nline2\n", encoding="utf-8")
    scoped_git_commit(worker.path, "Worker edits app", allowed_paths=["app.py"])

    # Divergent edit on main
    (repo / "app.py").write_text("main-line1\nline2\n", encoding="utf-8")
    scoped_git_commit(repo, "Main edits app", allowed_paths=["app.py"])
    main_head_before = _git(repo, "rev-parse", "HEAD")

    res = boss_merge_worker(repo, worker, cfg=cfg)
    assert res.merged is False
    assert res.conflict is True
    assert res.reason == "merge_conflict"
    assert _git(repo, "rev-parse", "HEAD") == main_head_before
    assert snapshot_dirty_paths(repo) == set()
    assert (repo / "app.py").read_text(encoding="utf-8") == "main-line1\nline2\n"

    items = needs_owner.open_items(cfg)
    assert any(item.get("kind") == "merge_conflict" for item in items)


def test_autopilot_and_ask_first_hourly_cap(tmp_path: Path):
    now = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
    cfg_ask = {
        "paths": {"data_dir": str(tmp_path)},
        "plan": {"worker_mode": "ask", "autopilot_hourly_cap": 2},
    }
    ok, reason = can_start_worker_run(cfg_ask, now=now, owner_approved=False)
    assert ok is False
    assert "ask" in reason.lower() or "approval" in reason.lower()

    ok2, _ = can_start_worker_run(cfg_ask, now=now, owner_approved=True)
    assert ok2 is True

    cfg_auto = {
        "paths": {"data_dir": str(tmp_path)},
        "plan": {"worker_mode": "autopilot", "autopilot_hourly_cap": 2},
    }
    assert can_start_worker_run(cfg_auto, now=now)[0] is True
    assert record_worker_run(cfg_auto, ident="A1", now=now) == 1
    assert record_worker_run(cfg_auto, ident="A2", now=now + timedelta(minutes=10)) == 2

    # Third run within the hour hits the cap
    ok3, reason3 = can_start_worker_run(cfg_auto, now=now + timedelta(minutes=20))
    assert ok3 is False
    assert "cap" in reason3.lower()

    # Over 60 minutes later, old runs roll off and autopilot can run again
    ok4, _ = can_start_worker_run(cfg_auto, now=now + timedelta(minutes=75))
    assert ok4 is True


def test_run_plan_with_worktrees_isolates_step_and_merges(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    plan_file = tmp_path / "PLAN.md"
    plan_file.write_text("## T1. Add helper file\nCreate helper.py.\n", encoding="utf-8")
    cfg = {
        "paths": {"data_dir": str(tmp_path / "data")},
        "plan": {"worker_mode": "autopilot", "autopilot_hourly_cap": 20},
    }
    (tmp_path / "data").mkdir()

    seen_workspaces: list[Path] = []

    def _runner(prompt: str, ws: Path, until: str) -> int:
        seen_workspaces.append(ws)
        (ws / "helper.py").write_text("OK = True\n", encoding="utf-8")
        return 0

    results = planrun.run_plan(
        plan_file,
        repo,
        runner=_runner,
        commit=planrun.git_commit,
        use_worktrees=True,
        worktrees_root=tmp_path / "workers",
        verify=lambda p: ((p / "helper.py").is_file(), "ok"),
        cfg=cfg,
    )
    assert len(results) == 1
    assert results[0].status == "ok"
    assert seen_workspaces and seen_workspaces[0] != repo
    assert (repo / "helper.py").read_text(encoding="utf-8") == "OK = True\n"


def test_config_and_settings_declare_plan_worker_controls():
    cfg = yaml.safe_load(repo_config_file().read_text(encoding="utf-8"))
    assert cfg["plan"]["worker_mode"] == "ask"
    assert int(cfg["plan"]["autopilot_hourly_cap"]) == 20
    assert cfg["plan"]["use_worktrees"] is True
    assert "plan.worker_mode" in FIELDS
    assert "plan.autopilot_hourly_cap" in FIELDS
    assert "plan.use_worktrees" in FIELDS

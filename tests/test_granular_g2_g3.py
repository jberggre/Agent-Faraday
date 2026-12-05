"""G2 (effort per session) and G3 (gitsafe branch panel & project_git_commit_push)."""
from __future__ import annotations

import inspect
import subprocess
from pathlib import Path

import pytest

from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.runtime import RunRequest
from faraday_ops.workbench.service import WorkbenchService


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "owner@example.com")
    _git(path, "config", "user.name", "Owner")
    (path / "base.txt").write_text("base\n", encoding="utf-8")
    _git(path, "add", "base.txt")
    _git(path, "commit", "-m", "Init")
    return path


def test_g2_run_request_validates_effort_levels(tmp_path: Path):
    for effort in ("", "low", "medium", "high"):
        req = RunRequest.from_body({"prompt": "Check", "workspace": str(tmp_path), "effort": effort})
        assert req.effort == effort

    with pytest.raises(WorkbenchError):
        RunRequest.from_body({"prompt": "Check", "workspace": str(tmp_path), "effort": "turbo"})


def test_g3_branch_panel_scoped_commit_merge_and_no_force_push(tmp_path: Path):
    repo = _init_repo(tmp_path / "proj")
    _git(repo, "checkout", "-b", "feat/demo")
    (repo / "wanted.py").write_text("X = 1\n", encoding="utf-8")
    (repo / "ignored.py").write_text("Y = 2\n", encoding="utf-8")

    svc = WorkbenchService({"paths": {}})

    summary = svc.project_branch_panel({"project": str(repo), "action": "summary"})
    assert summary["ok"] is True
    assert summary["branch"] == "feat/demo"
    assert summary["clean"] is False
    assert "wanted.py" in summary["dirty_files"]

    # Scoped commit stages ONLY wanted.py, leaving ignored.py untouched
    res = svc.project_branch_panel({"project": str(repo), "action": "commit", "message": "Add wanted", "paths": ["wanted.py"]})
    assert res["ok"] is True
    dirty = svc.project_branch_panel({"project": str(repo), "action": "summary"})
    assert "ignored.py" in dirty["dirty_files"]

    # Clean ignored.py before merging
    (repo / "ignored.py").unlink()
    merged = svc.project_branch_panel({"project": str(repo), "action": "merge", "source_branch": "feat/demo", "target_branch": "main"})
    assert merged["ok"] is True
    assert (repo / "wanted.py").exists()

    # Force push is ALWAYS refused; unconfirmed push is refused
    with pytest.raises(WorkbenchError):
        svc.project_branch_panel({"project": str(repo), "action": "push", "confirmed": True, "force": True})
    with pytest.raises(WorkbenchError):
        svc.project_branch_panel({"project": str(repo), "action": "push", "confirmed": False, "force": False})


def test_g3_project_git_commit_push_uses_gitsafe_not_raw_subprocess():
    src = inspect.getsource(WorkbenchService.project_git_commit_push)
    assert "gitsafe" in src
    assert "subprocess.run" not in src

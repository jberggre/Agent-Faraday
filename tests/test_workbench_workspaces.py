from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops.workbench import WorkbenchStore, gitsafe
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.service import WorkbenchError, WorkbenchService
from faraday_ops.workbench.workspaces import (
    WorkspaceError,
    WorkspaceService,
    configured_roots,
)


def _service(tmp_path: Path, roots: list[str], runner=None) -> WorkspaceService:
    return WorkspaceService({}, roots=roots, repo_root=tmp_path, runner=runner)


def _completed(stdout: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["git"], code, stdout=stdout, stderr="")


def test_configured_roots_prefers_workbench_and_falls_back_to_offload():
    assert configured_roots({"workbench": {"workspaces": {"roots": ["/a"]}}}) == ["/a"]
    assert configured_roots({"offload": {"cwd_roots": ["."]}}) == ["."]
    assert configured_roots({}) is None


def test_canonical_workspace_id_resolves_only_inside_a_root(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "sub").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    service = _service(tmp_path, [str(root)])

    listed = service.list()
    assert listed["roots"] == [str(root.resolve())]
    row = listed["rows"][0]
    assert row["id"].startswith("ws-")
    assert row["label"] == "repo"
    assert service.get(row["id"])["workspace"]["path"] == str(root.resolve())
    assert service.resolve(row["id"]) == root.resolve()
    assert service.resolve(str(root / "sub")) == (root / "sub").resolve()
    with pytest.raises(WorkspaceError, match="outside"):
        service.resolve(str(outside))
    with pytest.raises(WorkspaceError, match="not registered"):
        service.get("ws-missing")


def test_git_state_is_read_only_and_ignores_non_repositories(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    calls: list[list[str]] = []

    def runner(argv):
        calls.append(argv)
        return _completed("## main...origin/main\n M changed.py\n?? new.py\n")

    service = _service(tmp_path, [str(root)], runner=runner)
    row = service.list()["rows"][0]
    assert row["branch"] == "main"
    assert row["changes"] == 2
    assert row["dirty"] is True
    # The repository's own fsmonitor and hooks never run in the server process.
    assert calls and calls[0][: len(gitsafe.SAFE_OPTIONS) + 3] == [
        "git", *gitsafe.SAFE_OPTIONS, "-C", str(root)
    ]
    assert calls[0][-1] == "--branch"

    def failed(argv):
        return subprocess.CompletedProcess(argv, 128, "", "fatal: not a git repository")

    row = _service(tmp_path, [str(root)], runner=failed).list()["rows"][0]
    assert row["status"] == "not_a_repo"
    assert "not a git repository" in row["detail"]


def test_missing_and_empty_roots_are_not_invented(tmp_path: Path):
    missing = _service(tmp_path, [str(tmp_path / "missing")])
    assert missing.list()["rows"] == []
    with pytest.raises(WorkspaceError):
        missing.resolve(str(tmp_path))


class FakeRuntime:
    def __init__(self) -> None:
        self.requests = []

    def start(self, request, *, own_tree=False):
        self.requests.append(request)
        return {
            "ok": True,
            "run": {"id": "run-1", "status": "running"},
            "session_id": "fs-1",
        }


def _workbench(tmp_path: Path, roots: list[str], runtime) -> WorkbenchService:
    store = WorkbenchStore(tmp_path / "workbench.db")
    store.migrate()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    return WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=_service(tmp_path, roots),
        runtime=runtime,
    )


def test_start_run_refuses_outside_the_declared_roots(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    runtime = FakeRuntime()
    service = _workbench(tmp_path, [str(root)], runtime)
    with pytest.raises(WorkbenchError) as error:
        service.start_run({"prompt": "x", "workspace": str(outside)})
    assert error.value.status == 403
    assert error.value.code == "workspace_not_allowed"
    assert runtime.requests == []


def test_start_run_canonicalizes_an_allowed_path(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    runtime = FakeRuntime()
    service = _workbench(tmp_path, [str(root)], runtime)
    payload = service.start_run({"prompt": "x", "workspace": str(root)})
    assert payload["run"]["id"] == "run-1"
    assert runtime.requests[0].workspace == str(root.resolve())

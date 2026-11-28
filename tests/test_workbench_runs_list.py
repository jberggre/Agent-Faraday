"""A per-project runs list: the App needs a project's latest run without scanning every run."""

from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops.workbench import WorkbenchStore
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.workspaces import WorkspaceService


@pytest.fixture
def service(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    store = WorkbenchStore(tmp_path / "runs.db")
    store.migrate()
    workbench = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=WorkspaceService({}, roots=[str(root)], repo_root=tmp_path),
    )
    return workbench, store


def _runs(store: WorkbenchStore, workspace: str, count: int, *, status: str = "succeeded") -> list[str]:
    ids = []
    for n in range(count):
        run_id = f"{Path(workspace).name}-{n}"
        store.create_run(run_id, workspace=workspace, prompt=f"task {n}", status=status)
        ids.append(run_id)
    return ids


def test_it_lists_only_the_asked_projects_runs_newest_first(service) -> None:
    workbench, store = service
    _runs(store, "/work/a", 3)
    _runs(store, "/work/b", 2)
    rows = workbench.runs(workspace="/work/a")["runs"]
    assert [r["id"] for r in rows] == ["a-2", "a-1", "a-0"]
    assert all(r["workspace"] == "/work/a" for r in rows)


def test_without_a_workspace_it_lists_the_newest_runs_overall(service) -> None:
    workbench, store = service
    _runs(store, "/work/a", 2)
    _runs(store, "/work/b", 2)
    rows = workbench.runs()["runs"]
    assert [r["id"] for r in rows][:2] == ["b-1", "b-0"]


def test_the_limit_is_bounded_and_defaults_small(service) -> None:
    workbench, store = service
    _runs(store, "/work/a", 60)
    assert len(workbench.runs(workspace="/work/a")["runs"]) == 10
    assert len(workbench.runs(workspace="/work/a", limit=500)["runs"]) == 50
    assert len(workbench.runs(workspace="/work/a", limit=0)["runs"]) == 1


def test_a_long_prompt_is_cut_in_the_list(service) -> None:
    workbench, store = service
    store.create_run("long", workspace="/work/a", prompt="x" * 5000, status="succeeded")
    assert len(workbench.runs(workspace="/work/a")["runs"][0]["prompt"]) <= 500


def test_an_unknown_project_gives_an_empty_list_not_an_error(service) -> None:
    workbench, _store = service
    assert workbench.runs(workspace="/nowhere")["runs"] == []


def test_the_lookup_uses_an_index_so_many_projects_stay_fast(service) -> None:
    _workbench, store = service
    with store.transaction() as connection:
        plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM runs WHERE workspace = ? ORDER BY created_at DESC LIMIT 5",
            ("/work/a",),
        ).fetchall()
    assert any("runs_workspace_created" in " ".join(map(str, row)) for row in plan), plan


def test_the_route_is_owner_only_and_filters_by_workspace(tmp_path: Path) -> None:
    import threading
    from urllib.parse import quote

    from faraday_ops.control import server as control_server
    from test_workbench_projects import request

    store = WorkbenchStore(tmp_path / "http.db")
    store.migrate()
    sessions = tmp_path / "s"
    sessions.mkdir()
    workbench = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=WorkspaceService({}, roots=[], repo_root=tmp_path),
    )
    _runs(store, "/work/a", 2)
    _runs(store, "/work/b", 1)
    socket_path = tmp_path / "control.sock"
    token_path = tmp_path / "control.token"
    server = control_server.make_server(
        {}, socket_path=socket_path, token_path=token_path,
        snapshot_fn=lambda _cfg: {"ok": True}, workbench=workbench,
    )
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        assert request(socket_path, "/v1/workbench/runs", "")[0] == 401
        status, payload = request(socket_path, f"/v1/workbench/runs?workspace={quote('/work/a')}&limit=5", token)
        assert status == 200
        assert [r["id"] for r in payload["runs"]] == ["a-1", "a-0"]
        status, payload = request(socket_path, "/v1/workbench/runs?limit=nonsense", token)
        assert status == 200 and len(payload["runs"]) == 3
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

"""Chats are light standalone threads, separate from projects."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from faraday_ops.control import server as control_server
from faraday_ops.workbench import WorkbenchStore
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.service import WorkbenchError, WorkbenchService
from faraday_ops.workbench.workspaces import WorkspaceService

from tests.test_workbench_projects import request


@pytest.fixture
def env(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    store = WorkbenchStore(tmp_path / "service.db")
    store.migrate()
    service = WorkbenchService(
        {"workbench": {"projects_home": str(root)}},
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=WorkspaceService({}, roots=[str(root)], repo_root=tmp_path, home=tmp_path),
        home=tmp_path,
    )
    return service, root, tmp_path


def test_new_chat_creates_no_project(env) -> None:
    service, root, _tmp = env
    before = sorted(p.name for p in root.iterdir())
    payload = service.create_chat({})
    created = payload["created"]
    assert created["project"] == ""
    assert created["id"]
    assert [c["id"] for c in payload["chats"]] == [created["id"]]
    assert service.projects()["projects"] == []
    assert sorted(p.name for p in root.iterdir()) == before
    assert service.discover_projects()["found"] == []


def test_chat_workspace_is_private_scratch_not_a_project(env) -> None:
    service, root, _tmp = env
    chat = service.create_chat({})["created"]
    result = service.chat_workspace({"id": chat["id"]})
    workspace = Path(result["workspace"])
    assert workspace.is_dir()
    assert not workspace.is_relative_to(root)
    # runs may use it
    assert service.workspace_service.resolve(str(workspace)) == workspace.resolve()
    # but it never shows up as a project or a discoverable project
    assert service.projects()["projects"] == []
    assert service.discover_projects()["found"] == []
    assert chat["id"] not in {Path(r["path"]).name for r in service.projects()["projects"]}


def test_move_chat_into_project(env) -> None:
    service, root, _tmp = env
    folder = root / "site"
    folder.mkdir()
    path = str(folder.resolve())
    service.add_project({"path": path})
    chat = service.create_chat({})["created"]
    service.update_chat({"id": chat["id"], "session_id": "fs-abc", "title": "Idea"})
    moved = service.move_chat({"id": chat["id"], "project": path})
    assert moved["moved"]["project"] == path
    row = next(c for c in service.chats()["chats"] if c["id"] == chat["id"])
    assert row["project"] == path
    assert row["session_id"] == "fs-abc"  # the thread keeps its history
    assert service.chat_workspace({"id": chat["id"]})["workspace"] == path


def test_move_chat_needs_a_listed_project(env) -> None:
    service, root, _tmp = env
    chat = service.create_chat({})["created"]
    with pytest.raises(WorkbenchError) as raised:
        service.move_chat({"id": chat["id"], "project": str(root / "nope")})
    assert raised.value.status == 404
    with pytest.raises(WorkbenchError):
        service.move_chat({"id": "chat-missing", "project": ""})


def test_remove_chat_and_rename(env) -> None:
    service, _root, _tmp = env
    chat = service.create_chat({"title": "First"})["created"]
    assert chat["title"] == "First"
    service.update_chat({"id": chat["id"], "title": "Renamed"})
    assert service.chats()["chats"][0]["title"] == "Renamed"
    assert service.remove_chat({"id": chat["id"]})["chats"] == []


def test_chats_routes_over_the_control_socket(env) -> None:
    service, _root, tmp = env
    socket_path = tmp / "control.sock"
    token_path = tmp / "control.token"
    server = control_server.make_server(
        {},
        socket_path=socket_path,
        token_path=token_path,
        snapshot_fn=lambda _cfg: {"ok": True},
        workbench=service,
    )
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, payload = request(socket_path, "/v1/workbench/chats", token)
        assert status == 200 and payload["chats"] == []
        status, payload = request(socket_path, "/v1/workbench/chats/create", token, "POST", {})
        assert status == 200 and payload["created"]["project"] == ""
        status, projects = request(socket_path, "/v1/workbench/projects", token)
        assert projects["projects"] == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_chat_scratch_survives_a_root_refresh_and_stays_unlisted(env) -> None:
    service, _root, _tmp = env
    chat = service.create_chat({})["created"]
    workspace = Path(service.chat_workspace({"id": chat["id"]})["workspace"])
    spaces = service.workspace_service
    spaces.refresh_extra_roots()
    assert spaces.resolve(str(workspace)) == workspace.resolve()
    assert str(workspace.resolve()) not in spaces.list()["roots"]
    assert workspace.resolve() not in spaces.scan_roots()

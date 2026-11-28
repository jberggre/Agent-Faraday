from __future__ import annotations

import http.client
import json
import socket
import sqlite3
import threading
from pathlib import Path

import pytest

from faraday_ops.control import server as control_server
from faraday_ops.workbench import WorkbenchStore
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.service import WorkbenchError, WorkbenchService
from faraday_ops.workbench.workspaces import WorkspaceService


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float = 5.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self.unix_path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def request(
    path: Path,
    route: str,
    token: str,
    method: str = "GET",
    body: dict | None = None,
):
    connection = UnixHTTPConnection(path)
    headers = {"Authorization": f"Bearer {token}"}
    encoded = json.dumps(body) if body is not None else None
    if encoded is not None:
        headers["Content-Type"] = "application/json"
    connection.request(method, route, body=encoded, headers=headers)
    response = connection.getresponse()
    raw = response.read().decode("utf-8")
    status = response.status
    connection.close()
    return status, json.loads(raw)


@pytest.fixture
def store(tmp_path: Path) -> WorkbenchStore:
    workbench_store = WorkbenchStore(tmp_path / "projects.db")
    workbench_store.migrate()
    return workbench_store


@pytest.fixture
def service(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    workbench_store = WorkbenchStore(tmp_path / "service.db")
    workbench_store.migrate()
    workbench = WorkbenchService(
        {},
        store=workbench_store,
        conversations=ConversationIndex(workbench_store, sessions),
        workspaces=WorkspaceService({}, roots=[str(root)], repo_root=tmp_path),
    )
    return workbench, root, tmp_path


def test_store_crud_and_ordering(store: WorkbenchStore, tmp_path: Path) -> None:
    assert store.list_projects() == []
    folders = {}
    for label in ("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Able"):
        folder = tmp_path / label
        folder.mkdir()
        folders[label] = str(folder.resolve())
        store.add_project(folders[label], label)

    store.pin_project(folders["Delta"], True)
    store.pin_project(folders["Echo"], True)
    with store.transaction() as connection:
        for label, opened in (
            ("Bravo", "2026-01-02T00:00:00+00:00"),
            ("Charlie", "2026-01-03T00:00:00+00:00"),
            ("Echo", "2026-01-01T00:00:00+00:00"),
            ("Able", "2026-01-03T00:00:00+00:00"),
        ):
            connection.execute(
                "UPDATE projects SET last_opened_at = ? WHERE path = ?",
                (opened, folders[label]),
            )

    rows = store.list_projects()
    assert [row["name"] for row in rows] == [
        "Echo",
        "Delta",
        "Able",
        "Charlie",
        "Bravo",
        "Alpha",
    ]
    assert rows[-1]["last_opened_at"] is None
    assert rows[0]["pinned"] == 1 and rows[-1]["pinned"] == 0

    assert store.touch_project(folders["Alpha"])["last_opened_at"] is not None
    assert store.remove_project(folders["Bravo"]) is not None
    assert [row["name"] for row in store.list_projects()] == [
        "Echo",
        "Delta",
        "Alpha",
        "Able",
        "Charlie",
    ]


def test_store_add_is_idempotent(store: WorkbenchStore, tmp_path: Path) -> None:
    folder = tmp_path / "same"
    folder.mkdir()
    path = str(folder.resolve())
    first = store.add_project(path, "First name")
    store.pin_project(path, True)
    again = store.add_project(path, "Different name")
    assert again["path"] == path
    assert again["name"] == "First name"
    assert again["pinned"] == 1
    assert again["added_at"] == first["added_at"]
    assert len(store.list_projects()) == 1


def test_old_database_without_projects_table_gains_it(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE runs (id TEXT PRIMARY KEY)")
    connection.execute("PRAGMA user_version=2")
    connection.commit()
    connection.close()

    store = WorkbenchStore(path)
    assert store.migrate() == 2
    assert "projects" in {
        row[0]
        for row in store.connection()
        .execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        .fetchall()
    }
    assert store.list_projects() == []


def test_service_rejects_bad_paths_without_storing_anything(service) -> None:
    workbench, root, base = service
    outside = base / "outside"
    outside.mkdir()
    (root / "a-file.txt").write_text("not a folder", encoding="utf-8")
    escaping_link = root / "escape"
    escaping_link.symlink_to(outside, target_is_directory=True)

    bad_paths = (
        str(base / "missing"),
        str(root / "a-file.txt"),
        str(outside),
        str(escaping_link),
        "root",
    )
    for bad_path in bad_paths:
        with pytest.raises(WorkbenchError) as error:
            workbench.add_project({"path": bad_path})
        assert error.value.status == 400
    assert workbench.projects()["projects"] == []


def test_service_name_default_and_eighty_character_limit(service) -> None:
    workbench, root, _base = service
    folder = root / "python 3.12"
    folder.mkdir()
    payload = workbench.add_project({"path": str(folder.resolve())})
    assert payload["projects"][0]["name"] == "python 3.12"

    other = root / "named"
    other.mkdir()
    long_name = "\x07" + "x" * 100
    payload = workbench.add_project(
        {"path": str(other.resolve()), "name": long_name}
    )
    named = next(
        row
        for row in payload["projects"]
        if row["path"] == str(other.resolve())
    )
    assert named["name"] == "x" * 80


def test_service_remove_unknown_is_fine_but_touch_and_pin_are_not(service) -> None:
    workbench, root, _base = service
    unknown = root / "unknown"
    unknown.mkdir()
    assert workbench.remove_project({"path": str(unknown.resolve())}) == {
        "ok": True,
        "projects": [],
    }
    with pytest.raises(WorkbenchError) as touch_error:
        workbench.touch_project({"path": str(unknown.resolve())})
    assert touch_error.value.status == 404
    with pytest.raises(WorkbenchError) as pin_error:
        workbench.pin_project({"path": str(unknown.resolve()), "pinned": True})
    assert pin_error.value.status == 404


def test_control_project_routes_are_owner_only_and_return_the_list(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    store = WorkbenchStore(tmp_path / "http.db")
    store.migrate()
    workbench = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=WorkspaceService({}, roots=[str(root)], repo_root=tmp_path),
    )
    socket_path = tmp_path / "control.sock"
    token_path = tmp_path / "control.token"
    server = control_server.make_server(
        {},
        socket_path=socket_path,
        token_path=token_path,
        snapshot_fn=lambda _cfg: {"ok": True, "kind": "snapshot"},
        workbench=workbench,
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, _payload = request(socket_path, "/v1/workbench/projects", "")
        assert status == 401
        status, payload = request(socket_path, "/v1/workbench/projects", token)
        assert status == 200 and payload == {"ok": True, "projects": []}

        folder = root / "python 3.12"
        folder.mkdir()
        status, payload = request(
            socket_path,
            "/v1/workbench/projects",
            token,
            "POST",
            {"path": str(folder.resolve())},
        )
        assert status == 200 and len(payload["projects"]) == 1
        assert payload["projects"][0]["path"] == str(folder.resolve())
        assert payload["projects"][0]["name"] == "python 3.12"

        status, payload = request(
            socket_path,
            "/v1/workbench/projects/touch",
            token,
            "POST",
            {"path": str(folder.resolve())},
        )
        assert status == 200 and payload["projects"][0]["last_opened_at"]
        status, payload = request(
            socket_path,
            "/v1/workbench/projects/pin",
            token,
            "POST",
            {"path": str(folder.resolve()), "pinned": True},
        )
        assert status == 200 and payload["projects"][0]["pinned"]
        status, payload = request(
            socket_path,
            "/v1/workbench/projects/remove",
            token,
            "POST",
            {"path": str(folder.resolve())},
        )
        assert status == 200 and payload["projects"] == []

        status, payload = request(
            socket_path, "/v1/workbench/projects", token, "POST", {}
        )
        assert status == 400
        status, _payload = request(
            socket_path, "/v1/workbench/projects/remove", "", "POST", {"path": ""}
        )
        assert status == 401
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_a_project_whose_folder_is_gone_can_still_be_removed_and_is_flagged(service) -> None:
    """Deleting or moving a project folder must not leave an entry that can never be removed."""
    import shutil

    workbench, root, _base = service
    folder = root / "doomed"
    folder.mkdir()
    workbench.add_project({"path": str(folder.resolve())})
    assert workbench.projects()["projects"][0]["exists"] is True

    shutil.rmtree(folder)
    listed = workbench.projects()["projects"]
    assert len(listed) == 1 and listed[0]["exists"] is False  # the UI can say "folder missing"
    assert workbench.remove_project({"path": listed[0]["path"]}) == {"ok": True, "projects": []}


def test_removing_by_a_path_that_is_not_a_stored_project_still_needs_a_valid_path(service) -> None:
    workbench, _root, base = service
    with pytest.raises(WorkbenchError) as error:
        workbench.remove_project({"path": str(base.resolve() / "outside-the-roots")})
    assert error.value.status == 400

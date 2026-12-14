from __future__ import annotations

from tests.conftest import repo_config_file

import http.client
import json
import os
import socket
import threading

from faraday_ops import paths
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from faraday_ops.control import server as control_server
from faraday_ops.workbench import WorkbenchStore
from faraday_ops.workbench import discover as discover_mod
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.service import WorkbenchError, WorkbenchService
from faraday_ops.workbench.workspaces import WorkspaceError, WorkspaceService
from tests.fs_names import ignores_case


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
def service(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    store = WorkbenchStore(tmp_path / "service.db")
    store.migrate()
    workbench = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=WorkspaceService({}, roots=[str(root)], repo_root=tmp_path),
    )
    return workbench, root, tmp_path


def folder(parent: Path, name: str, marker: str) -> Path:
    created = parent / name
    created.mkdir(parents=True, exist_ok=True)
    if marker == ".git":
        (created / ".git").mkdir()
    else:
        (created / marker).write_text("{}", encoding="utf-8")
    return created


def set_mtime(path: Path, moment: int) -> None:
    os.utime(path, (moment, moment))


def test_discover_finds_git_node_python_and_web_newest_first(service) -> None:
    workbench, root, _base = service
    projects = (
        folder(root, "git-app", ".git"),
        folder(root, "node-app", "package.json"),
        folder(root, "python-app", "pyproject.toml"),
        folder(root, "web-app", "index.html"),
    )
    for index, path in enumerate(projects):
        set_mtime(path, 1_700_000_000 + index)

    result = workbench.discover_projects()

    assert result["ok"] is True
    assert result["scanned"] == [str(root)]
    assert result["truncated"] is False
    assert [(item["name"], item["kind"]) for item in result["found"]] == [
        ("web-app", "web"),
        ("python-app", "python"),
        ("node-app", "node"),
        ("git-app", "git"),
    ]
    assert [item["path"] for item in result["found"]] == [
        str(path) for path in reversed(projects)
    ]
    assert all(
        datetime.fromisoformat(item["modified"]).utcoffset().total_seconds() == 0
        for item in result["found"]
    )


def test_discover_requirements_txt_counts_as_python(service) -> None:
    workbench, root, _base = service
    folder(root, "requirements-app", "requirements.txt")

    found = workbench.discover_projects()["found"]

    assert [(item["name"], item["kind"]) for item in found] == [
        ("requirements-app", "python")
    ]


def test_discover_does_not_descend_into_a_found_project(service) -> None:
    workbench, root, _base = service
    outer = folder(root, "outer", ".git")
    folder(outer, "nested", "package.json")

    found = workbench.discover_projects()["found"]

    assert [item["name"] for item in found] == ["outer"]


@pytest.mark.parametrize(
    "skipped",
    (
        ".hidden",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        ".worktrees",
    ),
)
def test_discover_skips_excluded_folders(service, skipped: str) -> None:
    workbench, root, _base = service
    folder(root / skipped, "child", "package.json")
    visible = folder(root, "visible", "package.json")

    found = workbench.discover_projects()["found"]

    assert [item["path"] for item in found] == [str(visible)]


def test_discover_skips_symlinked_folders(service) -> None:
    workbench, root, base = service
    outside = base / "outside"
    outside.mkdir()
    external = folder(outside, "external", "package.json")
    (root / "linked").symlink_to(external, target_is_directory=True)
    visible = folder(root, "visible", ".git")

    found = workbench.discover_projects()["found"]

    assert [item["path"] for item in found] == [str(visible)]


def test_discover_respects_depth_limit(service) -> None:
    workbench, root, _base = service
    within = folder(root / "one" / "two", "depth-three", "package.json")
    folder(root / "one" / "two" / "three", "depth-four", "package.json")

    found = workbench.discover_projects()["found"]

    assert [item["path"] for item in found] == [str(within)]


def test_discover_skips_projects_already_in_the_store(service) -> None:
    workbench, root, _base = service
    added = folder(root, "added", ".git")
    folder(root, "visible", "package.json")
    workbench.add_project({"path": str(added)})

    found = workbench.discover_projects()["found"]

    assert [item["name"] for item in found] == ["visible"]


def test_discover_caps_results_and_reports_truncation(service) -> None:
    workbench, root, _base = service
    paths = []
    for index in range(51):
        path = folder(root, f"p{index:02d}", "package.json")
        set_mtime(path, 1_700_000_000 + index)
        paths.append(path)

    result = workbench.discover_projects()

    assert len(result["found"]) == 50
    assert result["truncated"] is True
    assert [item["path"] for item in result["found"]] == [
        str(path) for path in reversed(paths[1:])
    ]


def test_discover_stops_at_the_directory_budget(service, monkeypatch) -> None:
    workbench, root, _base = service
    monkeypatch.setattr(discover_mod, "MAX_DIRECTORIES", 3)
    folder(root / "one" / "two", "deeper", "package.json")

    result = workbench.discover_projects()

    assert result["found"] == []
    assert result["truncated"] is True


def test_discover_returns_nothing_when_no_roots_are_configured(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    store = WorkbenchStore(tmp_path / "service.db")
    store.migrate()
    workbench = WorkbenchService(
        {}, store=store, conversations=ConversationIndex(store, sessions)
    )

    assert workbench.discover_projects() == {
        "ok": True,
        "found": [],
        "scanned": [],
        "truncated": False,
    }

    empty_service = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=WorkspaceService({}, roots=[], repo_root=tmp_path),
    )
    assert empty_service.discover_projects()["found"] == []


def test_create_project_makes_a_folder_and_git_repository(service) -> None:
    workbench, root, _base = service

    result = workbench.create_project({"name": "My New Project"})

    target = root / "my-new-project"
    assert result["ok"] is True
    assert result["created"] == {
        "path": str(target),
        "name": "My New Project",
        "git": True,
    }
    assert target.is_dir()
    assert (target / ".git").exists()
    stored = next(row for row in result["projects"] if row["path"] == str(target))
    assert stored["name"] == "My New Project"


def test_create_project_keeps_the_folder_when_git_is_missing(service, monkeypatch) -> None:
    workbench, root, _base = service

    def missing_git(*_args, **_kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(discover_mod.subprocess, "run", missing_git)
    result = workbench.create_project({"name": "No Git"})

    target = root / "no-git"
    assert target.is_dir()
    assert not (target / ".git").exists()
    assert result["created"] == {
        "path": str(target),
        "name": "No Git",
        "git": False,
    }


@pytest.mark.parametrize(
    ("name", "slug"),
    (
        ("Hello, World!", "hello-world"),
        ("  Mixed_CASE 99%%  ", "mixed-case-99"),
        ("Café ☕", "cafe"),
        ("A---B___C", "a-b-c"),
        ("a" * 100, "a" * 60),
    ),
)
def test_create_project_slug_rules(service, name: str, slug: str) -> None:
    workbench, _root, _base = service

    result = workbench.create_project({"name": name})

    assert Path(result["created"]["path"]).name == slug
    assert result["created"]["name"] == name


@pytest.mark.parametrize("name", ("", "   ", "!!!", "日本語", None, 123))
def test_create_project_rejects_names_without_a_slug(service, name) -> None:
    workbench, root, _base = service

    with pytest.raises(WorkbenchError) as error:
        workbench.create_project({"name": name})

    assert error.value.status == 400
    assert error.value.code == "invalid_project_name"
    assert list(root.iterdir()) == []


def test_create_project_reuses_an_empty_folder(service) -> None:
    workbench, root, _base = service
    existing = root / "empty"
    existing.mkdir()

    result = workbench.create_project({"name": "Empty"})

    assert result["created"]["path"] == str(existing)
    assert (existing / ".git").exists()


def test_create_project_refuses_a_non_empty_folder_without_changing_it(service) -> None:
    workbench, root, _base = service
    existing = root / "taken"
    existing.mkdir()
    (existing / "keep.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(WorkbenchError) as error:
        workbench.create_project({"name": "Taken"})

    assert error.value.status == 409
    assert error.value.code == "project_exists"
    assert sorted(path.name for path in existing.iterdir()) == ["keep.txt"]
    assert (existing / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert workbench.projects()["projects"] == []


@pytest.mark.parametrize(
    ("name", "slug"),
    (
        ("../escape", "escape"),
        ("/tmp/escape-outside", "tmp-escape-outside"),
        ("../../etc/passwd", "etc-passwd"),
    ),
)
def test_create_project_keeps_names_inside_the_root(service, name: str, slug: str) -> None:
    workbench, root, base = service

    result = workbench.create_project({"name": name})

    target = Path(result["created"]["path"])
    assert target.parent == root
    assert target.name == slug
    assert target.is_dir()
    assert not (base / slug).exists()


def test_control_project_discover_and_create_routes(service, tmp_path: Path) -> None:
    workbench, root, _base = service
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
        status, _payload = request(socket_path, "/v1/workbench/projects/discover", "")
        assert status == 401

        discovered = folder(root, "from-http", ".git")
        status, payload = request(
            socket_path, "/v1/workbench/projects/discover", token
        )
        assert status == 200 and payload["ok"] is True
        assert [item["path"] for item in payload["found"]] == [str(discovered)]

        status, _payload = request(
            socket_path,
            "/v1/workbench/projects/create",
            "",
            "POST",
            {"name": "http created"},
        )
        assert status == 401

        status, payload = request(
            socket_path,
            "/v1/workbench/projects/create",
            token,
            "POST",
            {"name": "http created"},
        )
        assert status == 200
        assert payload["created"]["name"] == "http created"
        assert Path(payload["created"]["path"]).parent == root
        assert (root / "http-created" / ".git").exists()

        status, payload = request(socket_path, "/v1/workbench/projects", token)
        assert status == 200
        assert [row["name"] for row in payload["projects"]] == ["http created"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _projects_home_services(
    tmp_path: Path,
    projects_home: str | Path | None,
    roots: tuple[Path, ...] = (),
    cfg: dict | None = None,
) -> tuple[WorkbenchService, WorkspaceService]:
    config = cfg if cfg is not None else {}
    sessions = tmp_path / "sessions"
    sessions.mkdir(exist_ok=True)
    store = WorkbenchStore(tmp_path / "service.db")
    store.migrate()
    workspaces = WorkspaceService(
        config,
        roots=[str(root) for root in roots],
        projects_home=projects_home,
        repo_root=tmp_path,
    )
    workbench = WorkbenchService(
        config,
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=workspaces,
    )
    return workbench, workspaces


def test_shipped_config_declares_the_projects_home_default() -> None:
    config_path = repo_config_file()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))

    assert config["workbench"]["projects_home"] == "~/Faraday Projects"


def test_projects_home_from_config_lets_create_project_without_roots(tmp_path: Path) -> None:
    home = tmp_path / "Faraday Projects"
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    store = WorkbenchStore(tmp_path / "fresh.db")
    store.migrate()
    config = {"workbench": {"projects_home": str(home)}}

    workbench = WorkbenchService(
        config, store=store, conversations=ConversationIndex(store, sessions)
    )

    assert workbench.workspace_service is not None
    result = workbench.create_project({"name": "Fresh Install"})
    assert result["created"]["path"] == str(home / "fresh-install")
    assert home.is_dir()
    assert workbench.workspace_service.roots == [home.resolve()]


def test_create_project_creates_projects_home_when_no_roots_are_configured(
    tmp_path: Path,
) -> None:
    home = tmp_path / "nested" / "Faraday Projects"
    workbench, workspaces = _projects_home_services(tmp_path, str(home))

    result = workbench.create_project({"name": "Brand New"})

    assert home.is_dir()
    assert home.stat().st_mode & 0o777 == 0o755
    assert result["created"]["path"] == str(home / "brand-new")
    assert workspaces.roots == [home.resolve()]


def test_discovery_before_creation_does_not_create_projects_home(tmp_path: Path) -> None:
    home = tmp_path / "projects"
    workbench, _workspaces = _projects_home_services(tmp_path, str(home))

    assert workbench.discover_projects() == {
        "ok": True,
        "found": [],
        "scanned": [],
        "truncated": False,
    }
    assert not home.exists()


def test_discovery_after_creation_lists_projects_in_projects_home(tmp_path: Path) -> None:
    home = tmp_path / "projects"
    workbench, _workspaces = _projects_home_services(tmp_path, str(home))
    workbench.create_project({"name": "Created"})
    folder(home, "discovered", ".git")

    result = workbench.discover_projects()

    assert [item["path"] for item in result["found"]] == [str(home / "discovered")]
    assert result["scanned"] == [str(home.resolve())]


def test_discovery_scans_an_existing_projects_home_without_creating_it(
    tmp_path: Path,
) -> None:
    home = tmp_path / "projects"
    home.mkdir()
    folder(home, "already-there", "package.json")
    workbench, workspaces = _projects_home_services(tmp_path, str(home))

    result = workbench.discover_projects()

    assert [item["name"] for item in result["found"]] == ["already-there"]
    assert result["scanned"] == [str(home.resolve())]
    # An existing projects folder is usable, or its projects would stop opening after a restart.
    assert workspaces.roots == [home.resolve()]


def test_projects_home_precedes_existing_roots_and_keeps_them_in_order(
    tmp_path: Path,
) -> None:
    first = tmp_path / "first"
    first.mkdir()
    subfolder = first / "sub"
    subfolder.mkdir()
    second = tmp_path / "second"
    second.mkdir()
    home = tmp_path / "projects"
    workspaces = WorkspaceService(
        {}, roots=[str(first), str(second)], projects_home=str(home), repo_root=tmp_path
    )

    assert workspaces.ensure_projects_home() == home.resolve()
    assert workspaces.roots == [home.resolve(), first.resolve(), second.resolve()]
    assert workspaces.resolve(str(subfolder)) == subfolder.resolve()


def test_projects_home_as_a_file_is_refused(tmp_path: Path) -> None:
    home = tmp_path / "projects"
    home.write_text("not a folder", encoding="utf-8")
    workbench, workspaces = _projects_home_services(tmp_path, str(home))

    with pytest.raises(WorkbenchError) as error:
        workbench.create_project({"name": "Nope"})
    assert error.value.status == 400
    assert error.value.code == "invalid_projects_home"
    assert "projects_home" in str(error.value)

    with pytest.raises(WorkbenchError) as discovery_error:
        workbench.discover_projects()
    assert discovery_error.value.code == "invalid_projects_home"
    assert home.read_text(encoding="utf-8") == "not a folder"
    assert workspaces.roots == []


def test_projects_home_as_a_symlink_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    home = tmp_path / "projects"
    home.symlink_to(target, target_is_directory=True)
    workbench, workspaces = _projects_home_services(tmp_path, str(home))

    with pytest.raises(WorkbenchError) as error:
        workbench.create_project({"name": "Nope"})
    assert error.value.status == 400
    assert error.value.code == "invalid_projects_home"
    assert "symlink" in str(error.value)

    with pytest.raises(WorkbenchError) as discovery_error:
        workbench.discover_projects()
    assert discovery_error.value.code == "invalid_projects_home"
    assert home.is_symlink()
    assert list(target.iterdir()) == []
    assert workspaces.roots == []


@pytest.mark.parametrize("value", (None, "", "   "))
def test_unset_or_empty_projects_home_keeps_the_first_configured_root(
    tmp_path: Path, value: str | None
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    config = {} if value is None else {"workbench": {"projects_home": value}}
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    store = WorkbenchStore(tmp_path / "old-behaviour.db")
    store.migrate()
    workspaces = WorkspaceService(config, roots=[str(root)], repo_root=tmp_path)
    workbench = WorkbenchService(
        config,
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=workspaces,
    )

    assert workspaces.projects_home is None
    assert workspaces.ensure_projects_home() is None
    result = workbench.create_project({"name": "Old Behaviour"})

    assert Path(result["created"]["path"]).parent == root
    assert workspaces.roots == [root.resolve()]


def test_create_project_still_refuses_with_no_roots_and_no_projects_home(
    tmp_path: Path,
) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    store = WorkbenchStore(tmp_path / "no-roots.db")
    store.migrate()
    workbench = WorkbenchService(
        {}, store=store, conversations=ConversationIndex(store, sessions)
    )

    with pytest.raises(WorkbenchError) as error:
        workbench.create_project({"name": "Nope"})

    assert error.value.status == 400
    assert error.value.code == "workspace_not_allowed"


def test_projects_home_expands_tilde_under_the_current_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    config = {"workbench": {"projects_home": "~/Faraday Projects"}}

    workspaces = WorkspaceService(config, repo_root=tmp_path)
    assert workspaces.projects_home == fake_home / "Faraday Projects"

    workbench, _workspaces = _projects_home_services(
        tmp_path, "~/Faraday Projects", cfg=config
    )
    result = workbench.create_project({"name": "Tilde"})

    assert Path(result["created"]["path"]).parent == fake_home / "Faraday Projects"
    assert (fake_home / "Faraday Projects").is_dir()


@pytest.fixture(autouse=True)
def _isolated_home_for_discovery(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _discovery_service(
    tmp_path: Path,
    home: Path,
    *,
    roots: tuple[Path, ...] = (),
    install_root: Path | None = None,
) -> tuple[WorkbenchService, WorkspaceService]:
    sessions = tmp_path / "discovery-sessions"
    sessions.mkdir(exist_ok=True)
    store = WorkbenchStore(tmp_path / "discovery.db")
    store.migrate()
    workspaces = WorkspaceService(
        {},
        roots=[str(path) for path in roots],
        repo_root=tmp_path,
        home=home,
        install_root=install_root,
    )
    workbench = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=workspaces,
        home=home,
    )
    return workbench, workspaces


def test_common_folders_finds_only_the_named_real_directories(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    names = (
        "Desktop",
        "Documents",
        "Projects",
        "projects",
        "code",
        "Code",
        "dev",
        "src",
        "repos",
        "workspace",
        "GitHub",
        "github",
    )
    if ignores_case(tmp_path):
        # One folder answers to both spellings here; it must still be listed once, under its real name.
        names = tuple(name for name in names if name not in {"projects", "Code", "github"})
    for name in names:
        (home / name).mkdir()
    (home / "Downloads").mkdir()
    (home / ".hidden").mkdir()
    (home / "notes.txt").write_text("not a folder", encoding="utf-8")
    target = home / "target"
    target.mkdir()
    (home / "code").rmdir()
    (home / "code").symlink_to(target, target_is_directory=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (home / "src").rmdir()
    (home / "src").symlink_to(outside, target_is_directory=True)

    assert discover_mod.common_folders(home) == [
        home / name for name in names if name not in {"code", "src"}
    ]


def test_discovery_scans_common_folders_plus_allowed_roots(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    desktop = home / "Desktop"
    documents = home / "Documents"
    desktop.mkdir()
    documents.mkdir()
    git_project = folder(desktop, "found-git", ".git")
    node_project = folder(documents, "found-node", "package.json")
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    allowed_project = folder(allowed, "allowed-app", "requirements.txt")
    workbench, _workspaces = _discovery_service(tmp_path, home, roots=(allowed,))

    result = workbench.discover_projects()

    found_paths = {item["path"] for item in result["found"]}
    assert found_paths == {
        str(git_project),
        str(node_project),
        str(allowed_project),
    }
    assert set(result["scanned"]) == {str(desktop), str(documents), str(allowed)}
    assert str(home) not in result["scanned"]


def test_discovery_excludes_the_faraday_install_tree_and_marker_folders(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    desktop = home / "Desktop"
    desktop.mkdir()
    install = desktop / "Faraday source"
    install.mkdir()
    folder(install / "web" / "workbench", "own-source", "index.html")
    folder(desktop / ".faraday", "hidden-app", "package.json")
    folder(desktop / ".worktrees", "worktree-app", "package.json")
    visible = folder(desktop, "visible-app", ".git")
    workbench, _workspaces = _discovery_service(
        tmp_path, home, roots=(install,), install_root=install
    )

    found_paths = [item["path"] for item in workbench.discover_projects()["found"]]

    assert found_paths == [str(visible)]


def test_add_found_registers_the_project_and_allows_runs(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    project = folder(home / "Desktop", "found-app", ".git")
    workbench, workspaces = _discovery_service(tmp_path, home)
    assert str(project) in {
        item["path"] for item in workbench.discover_projects()["found"]
    }

    payload = workbench.add_found_project({"path": str(project)})

    assert [row["path"] for row in payload["projects"]] == [str(project.resolve())]
    assert workspaces.resolve(str(project)) == project.resolve()
    state = paths.state_file("project_folders.json")
    assert json.loads(state.read_text(encoding="utf-8")) == [str(project.resolve())]


@pytest.mark.parametrize("kind", ("unknown", "symlink", "outside", "dotdot"))
def test_add_found_refuses_paths_discovery_did_not_return(
    tmp_path: Path, kind: str
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    desktop = home / "Desktop"
    desktop.mkdir()
    project = folder(desktop, "found-app", ".git")
    workbench, workspaces = _discovery_service(tmp_path, home)
    assert str(project) in {
        item["path"] for item in workbench.discover_projects()["found"]
    }
    unknown = folder(home / "Downloads", "unknown-app", ".git")
    outside = folder(tmp_path / "elsewhere", "outside-app", ".git")
    linked = desktop / "linked-app"
    linked.symlink_to(project, target_is_directory=True)
    bad_paths = {
        "unknown": str(unknown),
        "symlink": str(linked),
        "outside": str(outside),
        "dotdot": str(project / ".." / "found-app"),
    }

    with pytest.raises(WorkbenchError) as error:
        workbench.add_found_project({"path": bad_paths[kind]})

    assert error.value.status == 400
    assert error.value.code == "project_not_found"
    assert workbench.projects()["projects"] == []
    assert workspaces.roots == []
    assert not paths.state_file("project_folders.json").exists()


def test_add_found_root_survives_a_new_workspace_service(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    project = folder(home / "Desktop", "found-app", ".git")
    workbench, _workspaces = _discovery_service(tmp_path, home)
    workbench.add_found_project({"path": str(project)})

    second = WorkspaceService({}, roots=[], repo_root=tmp_path, home=home)
    assert second.resolve(str(project)) == project.resolve()

    another = folder(home / "Documents", "second-app", ".git")
    paths.state_file("project_folders.json").write_text(
        json.dumps([str(project.resolve()), str(another.resolve())]), encoding="utf-8"
    )
    second.refresh_extra_roots()
    assert second.resolve(str(another)) == another.resolve()


@pytest.mark.parametrize(
    "case", ("not_json", "not_a_list", "relative", "missing", "symlink", "too_many")
)
def test_hostile_project_folders_file_is_ignored(tmp_path: Path, case: str) -> None:
    home = tmp_path / "home"
    home.mkdir()
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    target = home / "target"
    target.mkdir()
    linked = home / "linked"
    linked.symlink_to(target, target_is_directory=True)
    entries = {
        "not_json": "not json",
        "not_a_list": {"path": str(target)},
        "relative": ["relative/path"],
        "missing": [str(tmp_path / "gone")],
        "symlink": [str(linked)],
        "too_many": [str(target)] * 201,
    }
    text = entries[case] if isinstance(entries[case], str) else json.dumps(entries[case])
    state = paths.state_file("project_folders.json")
    state.write_text(text, encoding="utf-8")
    workspaces = WorkspaceService(
        {}, roots=[str(allowed)], repo_root=tmp_path, home=home
    )

    assert workspaces.roots == [allowed.resolve()]
    with pytest.raises(WorkspaceError):
        workspaces.resolve(str(target))
    assert state.read_text(encoding="utf-8") == text


def test_ordinary_add_still_refuses_a_discovered_path_outside_the_roots(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    project = folder(home / "Desktop", "found-app", ".git")
    workbench, _workspaces = _discovery_service(tmp_path, home)
    assert str(project) in {
        item["path"] for item in workbench.discover_projects()["found"]
    }

    with pytest.raises(WorkbenchError) as error:
        workbench.add_project({"path": str(project)})

    assert error.value.status == 400
    assert error.value.code == "invalid_project_path"
    assert workbench.projects()["projects"] == []


def test_control_add_found_route_is_owner_only_and_works(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    project = folder(home / "Desktop", "found-app", ".git")
    workbench, workspaces = _discovery_service(tmp_path, home)
    socket_path = tmp_path / "add-found-control.sock"
    token_path = tmp_path / "add-found-control.token"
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
        status, _payload = request(
            socket_path,
            "/v1/workbench/projects/add-found",
            "",
            "POST",
            {"path": str(project)},
        )
        assert status == 401

        status, payload = request(
            socket_path,
            "/v1/workbench/projects/add-found",
            token,
            "POST",
            {"path": str(project)},
        )
        assert status == 200 and payload["ok"] is True
        assert [row["path"] for row in payload["projects"]] == [str(project.resolve())]
        assert workspaces.resolve(str(project)) == project.resolve()

        unknown = folder(home / "Downloads", "unknown-app", ".git")
        status, payload = request(
            socket_path,
            "/v1/workbench/projects/add-found",
            token,
            "POST",
            {"path": str(unknown)},
        )
        assert status == 400
        assert payload["error"] == {
            "code": "project_not_found",
            "message": "project not found",
        }
        assert len(workbench.projects()["projects"]) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

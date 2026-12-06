"""Guided setup HTTP routes: owner gate, folder picker, saving folders, and test start."""
from __future__ import annotations

import json
import subprocess

import pytest

from faraday_ops import connectors
from faraday_ops.workbench import host
from tests.test_workbench_runtime_http import request, start


@pytest.fixture
def home(tmp_path, monkeypatch):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fhome"))
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    monkeypatch.delenv("CONNECTOR_ROOT", raising=False)
    return home_dir


@pytest.fixture
def server(tmp_path, home):
    made, sock, token, thread, _ws, _rt = start(tmp_path, [])

    def call(route: str, method: str = "GET", body: dict | None = None, who: str = token):
        status, raw = request(sock, route, who, method, body)
        return status, json.loads(raw or "{}")

    yield call, made
    made.shutdown()
    thread.join(timeout=2)
    made.server_close()


def test_owner_only_for_every_setup_route(server):
    call, _made = server
    assert call("/v1/addons/folders", who="wrong")[0] in (401, 403)
    assert call("/v1/addons/setup?id=connector:notion", who="wrong")[0] in (401, 403)
    assert call("/v1/addons/setup/folder", "POST", {}, who="wrong")[0] in (401, 403)
    assert call("/v1/addons/setup/test", "POST", {}, who="wrong")[0] in (401, 403)


def test_read_routes_refuse_post(server):
    call, _made = server
    assert call("/v1/addons/folders", "POST", {})[0] == 405
    assert call("/v1/addons/setup", "POST", {})[0] == 405


def test_folders_route_lists_and_refuses_bad_paths(server, home, tmp_path):
    call, _made = server
    docs = home / "docs"
    docs.mkdir()
    (home / ".ssh").mkdir()
    (home / "file.txt").write_text("x", encoding="utf-8")
    (home / "out-link").symlink_to(tmp_path / "outside")

    code, listed = call("/v1/addons/folders")
    assert code == 200 and listed["ok"] is True
    assert listed["ok_to_choose"] is False
    assert [row["name"] for row in listed["folders"]] == ["docs"]

    code, sub = call(f"/v1/addons/folders?path={docs}")
    assert code == 200 and sub["ok_to_choose"] is True and sub["parent"] == str(home.resolve())

    for bad in ("..", "~/.ssh", "/etc", "/", "a%00b", str(home / "file.txt"), str(home / "out-link")):
        status, payload = call(f"/v1/addons/folders?path={bad}")
        assert status == 400 and payload["ok"] is False
        assert payload["error"]["code"] == "folder"


def test_setup_route_returns_steps_without_secret_values(server, monkeypatch):
    call, _made = server
    secret = "-".join(("notion", "token", "marker"))
    monkeypatch.setenv("NOTION_TOKEN", secret)

    code, payload = call("/v1/addons/setup?id=connector:notion")
    assert code == 200
    assert payload["ok"] is True
    assert payload["id"] == "connector:notion"
    assert payload["name"] == "Notion"
    assert [step["kind"] for step in payload["steps"]] == ["about", "key", "test"]
    assert payload["steps"][1]["done"] is True
    assert secret not in json.dumps(payload)

    for missing in ("connector:nope", "connector:telegram", "connector:open" + "bam" + "bu", "notion", ""):
        assert call(f"/v1/addons/setup?id={missing}")[0] == 404


def test_setup_folder_saves_only_folder_step_inside_home(server, home, tmp_path):
    call, _made = server
    work = home / "work"
    work.mkdir()
    (home / ".ssh").mkdir()
    (home / "file.txt").write_text("x", encoding="utf-8")
    (home / "out-link").symlink_to(tmp_path / "outside")

    code, saved = call(
        "/v1/addons/setup/folder",
        "POST",
        {"id": "connector:filesystem", "env": "CONNECTOR_ROOT", "path": str(work)},
    )
    assert code == 200
    assert saved == {"ok": True, "path": str(work.resolve())}
    secrets_file = home / ".config" / "faraday" / "secrets.env"
    assert f"CONNECTOR_ROOT={work.resolve()}" in secrets_file.read_text(encoding="utf-8")

    for body in (
        {"id": "connector:notion", "env": "NOTION_TOKEN", "path": str(work)},
        {"id": "connector:filesystem", "env": "NOTION_TOKEN", "path": str(work)},
        {"id": "connector:filesystem", "env": "CONNECTOR_ROOT", "path": str(home)},
        {"id": "connector:filesystem", "env": "CONNECTOR_ROOT", "path": ""},
        {"id": "connector:filesystem", "env": "CONNECTOR_ROOT", "path": ".."},
        {"id": "connector:filesystem", "env": "CONNECTOR_ROOT", "path": "~/.ssh"},
        {"id": "connector:filesystem", "env": "CONNECTOR_ROOT", "path": "/etc"},
        {"id": "connector:filesystem", "env": "CONNECTOR_ROOT", "path": "/"},
        {"id": "connector:filesystem", "env": "CONNECTOR_ROOT", "path": "a\x00b"},
        {"id": "connector:filesystem", "env": "CONNECTOR_ROOT", "path": str(home / "file.txt")},
        {"id": "connector:filesystem", "env": "CONNECTOR_ROOT", "path": str(home / "out-link")},
        {"id": "connector:nope", "env": "CONNECTOR_ROOT", "path": str(work)},
        {"id": "connector:telegram", "env": "CONNECTOR_ROOT", "path": str(work)},
    ):
        status, err = call("/v1/addons/setup/folder", "POST", body)
        assert status == 400 and err["ok"] is False, body


def test_setup_test_installs_enables_and_keeps_off_on_failure(server, monkeypatch):
    call, made = server
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: pytest.fail("started real process"))

    seen = []

    def fake_enable(cid, manager):
        seen.append((cid, manager))
        return {"ok": True, "id": cid, "enabled": True, "tools": ["notion.search(query)"]}

    monkeypatch.setattr(connectors, "enable", fake_enable)
    assert not connectors.is_installed("notion")
    code, payload = call("/v1/addons/setup/test", "POST", {"id": "connector:notion"})
    assert code == 200
    assert payload == {"ok": True, "tools": ["notion.search(query)"]}
    assert connectors.is_installed("notion")
    assert seen == [("notion", made.workbench.mcp)]

    notion = connectors.get("notion")
    assert notion is not None
    state_file = connectors.state_path()
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps({"notion": {"pin": connectors._pin(notion), "tools": []}}),
        encoding="utf-8",
    )
    assert connectors.enabled(notion) is True

    long_reason = "it did not start: spawn npx ENOENT " + ("x" * 700)

    def fail_enable(*_a, **_k):
        raise connectors.ConnectorError(long_reason)

    monkeypatch.setattr(connectors, "enable", fail_enable)
    code, failed = call("/v1/addons/setup/test", "POST", {"id": "connector:notion"})
    assert code == 200
    assert failed["ok"] is False
    assert failed["words"] == "A program it needs (Node.js or uv) is not on this computer."
    assert len(failed["detail"]) == 500
    assert failed["detail"] == long_reason[:500]
    assert connectors.enabled(notion) is False


def test_host_upstream_timeout_waits_for_setup_test():
    assert host.upstream_timeout("/v1/addons/setup/test") == host.upstream_timeout("/v1/connectors/enable")
    assert host.upstream_timeout("/v1/addons/setup/test") > connectors.FIRST_START_S


def test_a_chosen_folder_that_is_gone_is_said_before_anything_starts(tmp_path, monkeypatch):
    from faraday_ops import connectors
    from faraday_ops.control import api

    row = connectors.Connector(id="demo", name="Demo", kind="mcp", needs=("DEMO_FOLDER",), mcp={"command": ["x"]})
    monkeypatch.setattr(connectors, "get", lambda _cid: row)
    for name in ("install", "enable"):
        monkeypatch.setattr(connectors, name, lambda *_a, **_k: pytest.fail("started"))
    monkeypatch.setattr(connectors, "disable", lambda _cid: {"ok": True})
    monkeypatch.setenv("DEMO_FOLDER", str(tmp_path / "gone"))
    said = api.addons_setup_test({"id": "connector:demo"}, None)
    assert said["ok"] is False and said["words"] == "The folder you chose is not there."

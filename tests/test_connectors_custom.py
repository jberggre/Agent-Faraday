from __future__ import annotations

import http.client
import json
import os
import socket
import stat
import threading
from pathlib import Path

import pytest
import yaml

from faraday_ops import cli, connectors, paths
from faraday_ops.control import server as control_server
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.service import WorkbenchService


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path) -> None:
        super().__init__("localhost", timeout=5)
        self.unix_path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def _request(path: Path, route: str, token: str = "", body: dict | None = None):
    connection = UnixHTTPConnection(path)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    connection.request(
        "POST",
        route,
        body=json.dumps(body) if body is not None else None,
        headers=headers,
    )
    response = connection.getresponse()
    result = json.loads(response.read().decode("utf-8"))
    status = response.status
    connection.close()
    return status, result


def test_custom_entries_merge_after_shipped_and_cannot_replace(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    owner = connectors.add(
        "My Notes",
        command="notes-agent",
        args=["serve", "--quiet"],
        needs=["NOTES_API_KEY"],
        summary="Private notes",
    )
    rows = connectors.load()
    assert rows[0].id == "telegram"
    assert rows[-1].id == owner["id"] == "my-notes"
    assert rows[-1].mcp == {"command": ["notes-agent", "serve", "--quiet"]}
    owner_row = next(row for row in connectors.rows() if row["id"] == owner["id"])
    assert owner_row["owner_label"] == "yours"
    with pytest.raises(connectors.ConnectorError):
        connectors.add("Notion", command="notes-agent")
    assert connectors.get("notion") is not None


def test_broken_owner_file_is_reported_without_hiding_shipped(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    (tmp_path / "connectors.yaml").write_text("connectors: [", encoding="utf-8")

    assert any(row.id == "notion" for row in connectors.load())
    assert connectors.owner_file_error()


def test_owner_write_is_atomic_private_and_refuses_symlinks(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    target = tmp_path / "connectors.yaml"
    original_replace = os.replace
    observed = []
    fail = False

    def capture_replace(source, destination):
        if fail:
            raise OSError("replacement failed")
        observed.append((Path(source), Path(destination)))
        return original_replace(source, destination)

    monkeypatch.setattr(connectors.os, "replace", capture_replace)
    connectors.add("Local Notes", command="notes-agent")

    assert observed and observed[-1][1] == target
    assert observed[-1][0].parent == tmp_path
    assert not observed[-1][0].exists()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    before = target.read_bytes()
    fail = True
    with pytest.raises(OSError, match="replacement failed"):
        connectors.add("Failed Notes", command="notes-agent")
    fail = False
    assert target.read_bytes() == before
    assert not list(tmp_path.glob(".connectors-*.tmp"))

    elsewhere = tmp_path / "elsewhere.yaml"
    elsewhere.write_text("untouched", encoding="utf-8")
    target.unlink()
    target.symlink_to(elsewhere)
    with pytest.raises(connectors.ConnectorError, match="symlink"):
        connectors.add("Another Notes", command="notes-agent")
    assert elsewhere.read_text(encoding="utf-8") == "untouched"


@pytest.mark.parametrize(
    "command",
    ["sh", "bash", "zsh", "dash", "fish", "cmd", "powershell", "pwsh", "env", "sudo", "doas", "pkexec", "/bin/bash"],
)
def test_shell_launchers_are_refused(tmp_path, monkeypatch, command):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    with pytest.raises(connectors.ConnectorError):
        connectors.add("Safe Name", command=command)
    assert not (tmp_path / "connectors.yaml").exists()


@pytest.mark.parametrize(
    "name",
    ["PATH", "LD_PRELOAD", "DYLD_INSERT_LIBRARIES", "PYTHONPATH", "NODE_OPTIONS", "BASH_ENV", "ENV", "IFS", "GIT_DIR", "A", "bad-name", "X" * 65],
)
def test_unsafe_environment_names_are_refused(tmp_path, monkeypatch, name):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    with pytest.raises(connectors.ConnectorError):
        connectors.add("Safe Name", command="notes-agent", needs=[name])
    assert not (tmp_path / "connectors.yaml").exists()


@pytest.mark.parametrize(
    "arg",
    [
        "TOKEN=literal-value",
        "api_key: literal-value",
        '{"token":"literal-value"}',
        "sk-abcdefghijklmnopqr",
        "Bearer literal-value",
        "--token",
    ],
)
def test_assignments_and_secret_shaped_arguments_are_refused(tmp_path, monkeypatch, arg):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    with pytest.raises(connectors.ConnectorError, match="secret entry"):
        connectors.add("Safe Name", command="notes-agent", args=[arg])
    assert not (tmp_path / "connectors.yaml").exists()


@pytest.mark.parametrize(
    ("name", "command", "args"),
    [
        ("bad\x00name", "notes-agent", []),
        ("Safe Name", "notes\nagent", []),
        ("Safe Name", "notes-agent", ["one\x7ftwo"]),
        ("A" * 81, "notes-agent", []),
        ("Safe Name", "notes-agent", ["x" * 1025]),
        ("Safe Name", "x" * 513, []),
        ("Freebuff helper", "notes-agent", []),
        ("Safe Name", "/opt/freebuff/bin/agent", []),
    ],
)
def test_control_characters_bounds_and_reserved_paths_are_refused(
    tmp_path, monkeypatch, name, command, args
):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    with pytest.raises(connectors.ConnectorError):
        connectors.add(name, command=command, args=args)
    assert not (tmp_path / "connectors.yaml").exists()


def test_remote_url_is_saved_without_starting_or_installing(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    entry = connectors.add("Remote Notes", url="https://notes.example/mcp")

    assert entry["mcp"] == {"url": "https://notes.example/mcp"}
    assert entry["needs"] == []
    assert not connectors.is_installed(entry["id"])


def test_installing_an_owner_entry_uses_existing_pack_and_stays_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path / "home"))
    plugins = tmp_path / "plugins"
    monkeypatch.setattr(connectors, "plugins_dir", lambda: plugins)
    owner = connectors.add(
        "Local Notes", command="notes-agent", args=["serve"], needs=["NOTES_API_KEY"]
    )
    assert not plugins.exists()

    result = connectors.install(owner["id"], environ={})
    pack = plugins / owner["id"]

    assert result["status"] == "installed_disabled"
    assert result["missing_env"] == ["NOTES_API_KEY"]
    assert json.loads((pack / "connector.json").read_text(encoding="utf-8"))["server"] == {
        "command": ["notes-agent", "serve"]
    }


def test_cli_accepts_the_documented_remote_form():
    args = cli.build_parser().parse_args(
        ["connectors", "add", "Remote Notes", "--url", "https://notes.example/mcp"]
    )
    assert args.action == "add"
    assert args.url == "https://notes.example/mcp"


@pytest.mark.parametrize(
    "url",
    ["http://notes.example/mcp", "https://user:pass@notes.example/mcp", "https://notes.example/mcp#fragment"],
)
def test_invalid_remote_urls_are_refused(tmp_path, monkeypatch, url):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    with pytest.raises(connectors.ConnectorError):
        connectors.add("Remote Notes", url=url)
    assert not (tmp_path / "connectors.yaml").exists()


def test_owner_catalog_is_limited_to_fifty(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    rows = [
        {
            "id": f"owner-{index}",
            "name": f"Owner {index}",
            "kind": "mcp",
            "summary": "",
            "needs": [],
            "mcp": {"command": ["notes-agent"]},
        }
        for index in range(50)
    ]
    (tmp_path / "connectors.yaml").write_text(
        yaml.safe_dump({"connectors": rows}), encoding="utf-8"
    )
    with pytest.raises(connectors.ConnectorError, match="50"):
        connectors.add("Last One", command="notes-agent")


def test_connectors_mutations_require_owner_http_auth(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path / "home"))
    server, socket_path, token_path = control_server.make_server(
        {},
        socket_path=tmp_path / "control.sock",
        token_path=tmp_path / "control.token",
        snapshot_fn=lambda _cfg: {"ok": True},
        interval=1,
    ), tmp_path / "control.sock", tmp_path / "control.token"
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, _ = _request(socket_path, "/v1/connectors/add", body={"name": "HTTP Notes", "command": "notes-agent"})
        assert status == 401
        status, added = _request(
            socket_path,
            "/v1/connectors/add",
            token,
            {"name": "HTTP Notes", "command": "notes-agent"},
        )
        assert status == 200 and added["ok"] is True
        status, _ = _request(
            socket_path,
            "/v1/connectors/remove",
            body={"id": added["id"]},
        )
        assert status == 401
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_owner_environment_names_can_be_saved_but_values_stay_out_of_catalog(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path / "home"))
    monkeypatch.setattr(
        "faraday_ops.workbench.service.init_wizard.DEFAULT_SECRETS",
        tmp_path / "secrets.env",
    )
    connectors.add("Private Notes", command="notes-agent", needs=["NOTES_API_KEY"])
    service = object.__new__(WorkbenchService)
    service.cfg = {}

    result = service.save_connector_secret("NOTES_API_KEY", "not-a-catalog-value")
    catalog_text = (tmp_path / "home" / "connectors.yaml").read_text(encoding="utf-8")

    assert result == {"ok": True, "env": "NOTES_API_KEY", "saved": True}
    assert "not-a-catalog-value" not in catalog_text
    assert "not-a-catalog-value" not in json.dumps(result)
    assert (tmp_path / "secrets.env").read_text(encoding="utf-8") == "NOTES_API_KEY=not-a-catalog-value\n"


def test_broken_owner_file_does_not_authorize_secret_names(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    monkeypatch.setattr(
        "faraday_ops.workbench.service.init_wizard.DEFAULT_SECRETS",
        tmp_path / "secrets.env",
    )
    (tmp_path / "connectors.yaml").write_text("connectors: [", encoding="utf-8")
    service = object.__new__(WorkbenchService)
    service.cfg = {}

    with pytest.raises(WorkbenchError, match="unknown connector"):
        service.save_connector_secret("NOTES_API_KEY", "not-a-catalog-value")


def test_connector_add_and_remove_http_routes_validate_payloads(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path / "home"))
    server, socket_path, token_path = control_server.make_server(
        {},
        socket_path=tmp_path / "control.sock",
        token_path=tmp_path / "control.token",
        snapshot_fn=lambda _cfg: {"ok": True},
        interval=1,
    ), tmp_path / "control.sock", tmp_path / "control.token"
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, added = _request(
            socket_path,
            "/v1/connectors/add",
            token,
            {"name": "Removable Notes", "command": "notes-agent"},
        )
        assert status == 200
        status, removed = _request(
            socket_path,
            "/v1/connectors/remove",
            token,
            {"id": added["id"]},
        )
        assert status == 200 and removed["ok"] is True
        assert connectors.get(added["id"]) is None
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

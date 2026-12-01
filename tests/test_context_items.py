from __future__ import annotations

import base64
import http.client
import json
import socket
import threading
from pathlib import Path
from urllib.parse import urlencode

import pytest

from faraday_ops.control import server as control_server
from faraday_ops.workbench.context_items import (
    ContextItemError,
    attach_file,
    list_project_files,
)
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.workspaces import WorkspaceService


def _encoded(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path):
        super().__init__("localhost", timeout=5)
        self.unix_path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def _request(path: Path, route: str, token: str, method: str = "GET", body=None):
    connection = _UnixHTTPConnection(path)
    headers = {"Authorization": f"Bearer {token}"}
    encoded = json.dumps(body) if body is not None else None
    if encoded is not None:
        headers["Content-Type"] = "application/json"
    connection.request(method, route, body=encoded, headers=headers)
    response = connection.getresponse()
    payload = json.loads(response.read().decode("utf-8"))
    status = response.status
    connection.close()
    return status, payload


def test_attach_file_cleans_traversal_and_never_overwrites(tmp_path: Path):
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "notes.txt"
    outside.write_text("outside", encoding="utf-8")

    first = attach_file(root, "../notes.txt", _encoded(b"inside"))
    second = attach_file(root, "notes.txt", _encoded(b"second"))

    assert first["path"] == ".faraday_attachments/notes.txt"
    assert second["path"] != first["path"]
    assert (root / first["path"]).read_bytes() == b"inside"
    assert outside.read_text(encoding="utf-8") == "outside"


def test_list_project_files_skips_symlinks_hidden_and_private_folders(tmp_path: Path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "visible.txt").write_text("yes", encoding="utf-8")
    (root / ".hidden.txt").write_text("no", encoding="utf-8")
    (root / ".faraday_attachments").mkdir()
    (root / ".faraday_attachments" / "upload.txt").write_text("no", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("no", encoding="utf-8")
    (root / "linked.txt").symlink_to(outside)

    result = list_project_files(root)

    assert result["files"] == ["visible.txt"]


@pytest.mark.parametrize(
    ("name", "data", "message"),
    [
        ("large.txt", b"x" * (5 * 1024 * 1024 + 1), "5 MiB"),
        ("bad.txt", None, "base64"),
        ("wrong.json", b"\xff", "UTF-8"),
        ("wrong.txt", b"hello\x00world", "NUL"),
        ("wrong.pdf", b"not a pdf", "PDF"),
        (".env", b"private", "secret"),
        ("id_rsa", b"private", "secret"),
        ("server.pem", b"private", "secret"),
        ("signing.key", b"private", "secret"),
        ("notes.txt", b"-----BEGIN OPENSSH " + b"PRIVATE KEY-----\nbody", "secret"),
    ],
)
def test_attach_file_rejects_unsafe_or_invalid_content(
    tmp_path: Path, name: str, data: bytes | None, message: str
):
    root = tmp_path / "project"
    root.mkdir()
    encoded = "not base64!" if data is None else _encoded(data)

    with pytest.raises(ContextItemError, match=message):
        attach_file(root, name, encoded)


def test_attach_file_rejects_attachment_directory_symlink(tmp_path: Path):
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / ".faraday_attachments").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ContextItemError, match="inside project"):
        attach_file(root, "notes.txt", _encoded(b"safe"))


def test_service_rejects_project_outside_configured_roots(tmp_path: Path):
    root = tmp_path / "allowed"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    store = WorkbenchStore(tmp_path / "workbench.db")
    store.migrate()
    service = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, tmp_path / "sessions"),
        workspaces=WorkspaceService({}, roots=[str(root)], repo_root=tmp_path),
    )

    with pytest.raises(WorkbenchError, match="outside the configured roots"):
        service.attach_file(str(outside), "notes.txt", _encoded(b"safe"))


def test_context_file_routes_attach_and_search_inside_workspace(tmp_path: Path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
    store = WorkbenchStore(tmp_path / "workbench.db")
    store.migrate()
    service = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, tmp_path / "sessions"),
        workspaces=WorkspaceService({}, roots=[str(root)], repo_root=tmp_path),
    )
    socket_path = tmp_path / "control.sock"
    token_path = tmp_path / "control.token"
    server = control_server.make_server(
        {},
        socket_path=socket_path,
        token_path=token_path,
        workbench=service,
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        status, attached = _request(
            socket_path,
            "/v1/workbench/projects/attach-file",
            token_path.read_text(encoding="utf-8").strip(),
            "POST",
            {
                "project": str(root),
                "name": "brief.md",
                "data_base64": _encoded(b"Project brief"),
            },
        )
        assert status == 200
        assert attached["path"] == ".faraday_attachments/brief.md"
        query = urlencode({"project": str(root), "q": "APP", "limit": 10})
        status, result = _request(
            socket_path,
            f"/v1/workbench/projects/files?{query}",
            token_path.read_text(encoding="utf-8").strip(),
        )
        assert status == 200
        assert result["files"] == ["src/app.py"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

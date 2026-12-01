from __future__ import annotations

import http.client
import json
import socket
import threading
from pathlib import Path

from faraday_ops import config as config_mod
from faraday_ops.control import server as control_server


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path) -> None:
        super().__init__("localhost", timeout=5.0)
        self.unix_path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def _request(path: Path, route: str, token: str = "", method: str = "GET", payload=None):
    conn = UnixHTTPConnection(path)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    body = None if payload is None else json.dumps(payload)
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, route, body=body, headers=headers)
    response = conn.getresponse()
    result = response.read().decode("utf-8")
    status = response.status
    conn.close()
    return status, json.loads(result) if result else {}


def _skill(root: Path, name: str, body: str = "Use the measured steps.\n") -> Path:
    # This fixture follows the contract: "A skill is a directory with a SKILL.md
    # whose front matter carries a name matching the folder and a non-empty description."
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: A local procedure.\n---\n\n{body}",
        encoding="utf-8",
    )
    return folder


def test_market_http_requires_owner_token_and_scans_approves_and_shares(
    tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path / "home"
    faraday_home = tmp_path / "faraday"
    source = _skill(home / ".claude" / "skills", "demo")
    faraday_home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FARADAY_HOME", str(faraday_home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(config_mod, "load", lambda path=None: {})

    socket_path = tmp_path / "control.sock"
    token_path = tmp_path / "control.token"
    server = control_server.make_server(
        {},
        socket_path=socket_path,
        token_path=token_path,
        interval=1.0,
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    token = token_path.read_text(encoding="utf-8").strip()
    try:
        status, _ = _request(socket_path, "/v1/market")
        assert status == 401

        status, listing = _request(socket_path, "/v1/market", token)
        assert status == 200
        assert listing["found"][0]["name"] == "demo"
        assert listing["enabled"] == []
        assert "entries" in listing["catalog"]
        status, _ = _request(
            socket_path, "/v1/market/scan", token, "PUT", {"name": "demo"}
        )
        assert status == 405

        status, preview = _request(
            socket_path,
            "/v1/market/scan",
            token,
            "POST",
            {"name": "demo", "source": "claude"},
        )
        assert status == 200
        assert preview["body"] == "Use the measured steps."
        assert preview["digest"]
        assert preview["warnings"] == []
        assert "do not claim the skill is safe" in preview["note"]

        status, enabled = _request(
            socket_path,
            "/v1/market/enable",
            token,
            "POST",
            {
                "name": "demo",
                "source": "claude",
                "digest": preview["digest"],
                "send_along": True,
            },
        )
        assert status == 200 and enabled["ok"] is True
        assert enabled["skill"]["enabled"] is True
        assert enabled["skill"]["send_along"] is True

        status, shared = _request(
            socket_path,
            "/v1/market/share",
            token,
            "POST",
            {"name": "demo", "tool": "claude"},
        )
        assert status == 200 and shared["ok"] is True
        assert (home / ".claude" / "skills" / "faraday-demo" / "faraday-managed.json").is_file()
        status, unshared = _request(
            socket_path,
            "/v1/market/unshare",
            token,
            "POST",
            {"name": "demo", "tool": "claude"},
        )
        assert status == 200 and unshared["ok"] is True

        installed = faraday_home / "skills" / "demo"
        (installed / "SKILL.md").write_text(
            (installed / "SKILL.md").read_text(encoding="utf-8") + "\nChanged after review.\n",
            encoding="utf-8",
        )
        status, changed_preview = _request(
            socket_path,
            "/v1/market/scan",
            token,
            "POST",
            {"name": "demo", "source": "faraday"},
        )
        assert status == 200
        (installed / "notes.md").write_text("Changed again.\n", encoding="utf-8")
        status, refusal = _request(
            socket_path,
            "/v1/market/approve",
            token,
            "POST",
            {"name": "demo", "digest": changed_preview["digest"]},
        )
        assert status == 409
        assert "changed" in refusal["error"].lower()

        status, fresh_preview = _request(
            socket_path,
            "/v1/market/scan",
            token,
            "POST",
            {"name": "demo", "source": "faraday"},
        )
        assert status == 200
        status, approved = _request(
            socket_path,
            "/v1/market/approve",
            token,
            "POST",
            {
                "name": "demo",
                "digest": fresh_preview["digest"],
                "send_along": True,
            },
        )
        assert status == 200 and approved["ok"] is True
        assert approved["skill"]["changed"] is False
        assert approved["skill"]["send_along"] is True

        status, disabled = _request(
            socket_path, "/v1/market/disable", token, "POST", {"name": "demo"}
        )
        assert status == 200 and disabled["ok"] is True
        assert disabled["skill"]["enabled"] is False
        assert source.is_dir()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

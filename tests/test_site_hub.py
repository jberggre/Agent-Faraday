"""Tests for Websites & Apps hub, GitHub links, telemetry, and Site Studio endpoints."""

from __future__ import annotations

import http.client
import json
import socket
import subprocess
import threading
import urllib.parse
from pathlib import Path

import pytest

from faraday_ops.control import netinfo
from faraday_ops.control import server as control_server
from faraday_ops.workbench import site_hub
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.workspaces import WorkspaceService


def test_normalize_github_url_handles_ssh_https_and_rejects_unsafe() -> None:
    gh = "github.com"
    assert site_hub.normalize_github_url(f"git@{gh}:owner/project-faraday.git") == "https://github.com/owner/project-faraday"
    assert site_hub.normalize_github_url("https://github.com/octocat/hello-world.git") == "https://github.com/octocat/hello-world"
    assert site_hub.normalize_github_url(f"ssh://git@{gh}/octocat/demo.git") == "https://github.com/octocat/demo"
    assert site_hub.normalize_github_url(f"https://token@{gh}/octocat/demo.git") == "https://github.com/octocat/demo"
    assert site_hub.normalize_github_url("https://gitlab.com/a/b.git") == ""
    assert site_hub.normalize_github_url("javascript:alert(1)") == ""


def test_wireguard_probe_handles_missing_binary_and_parses_dump(monkeypatch) -> None:
    monkeypatch.setattr(netinfo.shutil, "which", lambda _cmd: None)
    missing = netinfo.wireguard()
    assert missing["available"] is False
    assert missing["interfaces"] == []

    monkeypatch.setattr(netinfo.shutil, "which", lambda _cmd: "/usr/bin/wg")
    sample = "wg0\tpriv\tpub\t51820\toff\nwg0\tpeerpub\t(none)\t1.2.3.4:51820\t10.0.0.2/32\t1700000\t10\t20\t25\n"
    monkeypatch.setattr(
        netinfo,
        "_run",
        lambda *_a, **_kw: subprocess.CompletedProcess(["wg"], 0, stdout=sample, stderr=""),
    )
    live = netinfo.wireguard()
    assert live["available"] is True
    assert live["interfaces"] == [{"name": "wg0", "listen_port": "51820", "peers": 1}]


def test_site_hub_collects_github_serves_orders_and_edits_safely(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fhome"))
    (tmp_path / "data").mkdir()

    home = tmp_path / "home"
    projects_home = home / "Projects"
    site_dir = projects_home / "my-site"
    site_dir.mkdir(parents=True)
    (site_dir / "index.html").write_text(
        '<!DOCTYPE html><html><head><link rel="stylesheet" href="style.css"></head><body><section><h1>Hi</h1></section></body></html>\n',
        encoding="utf-8",
    )
    (site_dir / "style.css").write_text("body { background: #000; }\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(site_dir)], check=True)
    subprocess.run(["git", "-C", str(site_dir), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(site_dir), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(site_dir), "remote", "add", "origin", "git@" + "github.com:octocat/my-site.git"], check=True)

    cfg = {
        "storage": {"sqlite_path": str(tmp_path / "data" / "knowledge.db")},
        "workbench": {"projects_home": str(projects_home)},
        "operator": {"site": {"cwd": str(site_dir), "command": ["node", "server.mjs"], "url": "http://127.0.0.1:18123/", "unit": "example-site.service"}},
        "models": {"roster": {}},
        "offload": {"providers": []},
    }
    store = WorkbenchStore(tmp_path / "data" / "workbench.db")
    ws = WorkspaceService(cfg, home=home)
    svc = WorkbenchService(cfg, store=store, workspaces=ws, home=home)
    svc.add_project({"path": str(site_dir), "name": "My Site"})

    fake_snap = {
        "site": {
            "url": "http://127.0.0.1:18123/",
            "public_url": "https://example.com",
            "unit": {"name": "example-site.service", "active": "active", "pid": 4242},
            "process": {"port": 18123, "pid": 4242},
            "http": {"ok": True, "status": 200, "ms": 4.2, "error": ""},
            "public_http": {"ok": True, "status": 200, "ms": 51.0, "error": ""},
        },
        "network": {
            "tunnel": {"active": True, "state": "active", "ingress": {"hostnames": ["example.com"], "services": [{"hostname": "example.com", "service": "http://127.0.0.1:18123"}]}},
            "tailscale": {"available": True, "online": True, "self": "node-1", "peers": 2},
            "wireguard": {"available": False, "detail": "not installed", "interfaces": []},
            "listeners": {"rows": [{"port": 18123, "process": "node"}]},
            "netdev": {"interfaces": [{"name": "eth0", "rx_bytes": 1024, "tx_bytes": 2048}]},
        },
    }
    monkeypatch.setattr(site_hub, "_loopback_health", lambda _u: {"status": "live", "server": {"pid": 4242, "node": "v22"}})

    overview = svc.sites_overview(snapshot=fake_snap, probe_http=False, include_logs=False)
    assert overview["ok"] is True
    assert len(overview["sites"]) == 1
    card = overview["sites"][0]
    assert card["name"] == "My Site"
    assert card["repo"]["github_url"] == "https://github.com/octocat/my-site"
    assert card["serve"]["live"] is True
    assert card["serve"]["public_url"] == "https://example.com"
    assert overview["telemetry"]["network"]["tailscale"]["peers"] == 2

    page = svc.site_page(str(site_dir))
    assert page["found"] is True
    assert page["entry"] == "index.html"
    assert page["css_file"] == "style.css"
    assert "<h1>Hi</h1>" in page["html"]

    saved = svc.save_site_page(
        {
            "project": str(site_dir),
            "entry": "index.html",
            "html": "<!DOCTYPE html><html><body><section><h1>Updated</h1></section></body></html>\n",
            "css_file": "style.css",
            "css": "body { background: #070b16; }\n",
        }
    )
    assert saved["ok"] is True
    assert "<h1>Updated</h1>" in (site_dir / "index.html").read_text(encoding="utf-8")
    assert "#070b16" in (site_dir / "style.css").read_text(encoding="utf-8")

    # Path containment rejects traversal and outside folders.
    with pytest.raises(WorkbenchError):
        svc.save_site_page({"project": str(site_dir), "entry": "../escape.html", "html": "<h1>No</h1>"})
    with pytest.raises(WorkbenchError):
        svc.site_page(str(tmp_path))
    with pytest.raises(WorkbenchError):
        svc.save_site_page({"project": str(site_dir), "entry": "bad.py", "html": json.dumps({"bad": 1})})


class _LocalUnixHTTP(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float = 10.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self.unix_path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def test_control_server_exposes_sites_overview_page_save_and_open_routes(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fhome"))
    (tmp_path / "data").mkdir()

    home = tmp_path / "home"
    projects_home = home / "Projects"
    site_dir = projects_home / "demo-web"
    site_dir.mkdir(parents=True)
    (site_dir / "index.html").write_text("<!DOCTYPE html><html><body><h1>Demo</h1></body></html>\n", encoding="utf-8")

    cfg = {
        "storage": {"sqlite_path": str(tmp_path / "data" / "knowledge.db")},
        "workbench": {"projects_home": str(projects_home)},
        "models": {"roster": {}},
        "offload": {"providers": []},
    }
    store = WorkbenchStore(tmp_path / "data" / "workbench.db")
    ws = WorkspaceService(cfg, home=home)
    workbench = WorkbenchService(cfg, store=store, workspaces=ws, home=home)

    sock = tmp_path / "control.sock"
    tok_path = tmp_path / "control.token"
    srv = control_server.make_server(
        cfg,
        socket_path=sock,
        token_path=tok_path,
        snapshot_fn=lambda _c: {"ok": True, "site": {}, "network": {"tailscale": {}, "tunnel": {}, "wireguard": {}, "listeners": {"rows": []}, "netdev": {"interfaces": []}}},
        workbench=workbench,
        interval=5.0,
    )
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    token = tok_path.read_text(encoding="utf-8").strip()

    def call(method: str, route: str, body: dict | None = None):
        conn = _LocalUnixHTTP(sock)
        headers = {"Authorization": f"Bearer {token}"}
        payload = None
        if body is not None:
            payload = json.dumps(body)
            headers["Content-Type"] = "application/json"
        conn.request(method, route, body=payload, headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8") or "{}")
        conn.close()
        return resp.status, data

    try:
        st, opened = call("POST", "/v1/workbench/sites/open", {"project": str(site_dir), "name": "Demo Web"})
        assert st == 200 and opened["ok"] is True

        st, listed = call("GET", "/v1/workbench/sites")
        assert st == 200 and listed["ok"] is True
        assert any(s["path"] == str(site_dir.resolve()) for s in listed["sites"])

        q = urllib.parse.urlencode({"project": str(site_dir)})
        st, page = call("GET", f"/v1/workbench/sites/page?{q}")
        assert st == 200 and page["found"] is True and "<h1>Demo</h1>" in page["html"]

        st, saved = call(
            "POST",
            "/v1/workbench/sites/save",
            {"project": str(site_dir), "entry": "index.html", "html": "<!DOCTYPE html><html><body><h1>Live</h1></body></html>\n"},
        )
        assert st == 200 and saved["ok"] is True
        assert "<h1>Live</h1>" in (site_dir / "index.html").read_text(encoding="utf-8")
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)

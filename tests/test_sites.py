"""Every site Faraday builds ships with the same health dashboard.

`faraday site new` scaffolds a small Node site (no npm dependencies) with a
`/api/health` snapshot and a `dashboard.html` that reads it, writes a systemd
user unit for hosting, and registers the site so `faraday check` watches it.
"""

from __future__ import annotations

import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

from faraday_ops import config as config_mod
from faraday_ops import health
from faraday_ops import sites

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
# The tests below launch node with a hand-written PATH, which need not contain the
# directory node lives in (GitHub's runners keep it in /usr/local/bin), so they
# launch it by absolute path.
NODE = shutil.which("node") or "node"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_scaffold_writes_a_site_with_its_dashboard(tmp_path: Path) -> None:
    site = sites.scaffold("Cactus Cards", tmp_path / "cactus", port=8200)
    root = Path(site["path"])
    for relative in ("server/server.mjs", "server/monitor.mjs", "public/index.html", "dashboard.html", "package.json", "README.md", ".gitignore"):
        assert (root / relative).is_file(), relative
    dashboard = (root / "dashboard.html").read_text(encoding="utf-8")
    assert "Cactus Cards" in dashboard and "/api/health" in dashboard
    for section in ("Server", "Traffic", "Content", "Machine", "Health checks", "Recent errors"):
        assert f"<h2>{section}" in dashboard, section
    unit = (root / "deploy" / "cactus-cards.service").read_text(encoding="utf-8")
    assert "ExecStart=" in unit and "PORT=8200" in unit and str(root) in unit
    assert site["slug"] == "cactus-cards"


def test_scaffold_refuses_a_non_empty_directory(tmp_path: Path) -> None:
    target = tmp_path / "taken"
    target.mkdir()
    (target / "x").write_text("x")
    with pytest.raises(sites.SiteError):
        sites.scaffold("Taken", target, port=8201)


def test_the_registry_round_trips_and_feeds_the_health_sweep(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    site = sites.scaffold("Shop Two", tmp_path / "shop-two", port=8202)
    sites.register(site)
    assert [row["slug"] for row in sites.load()] == ["shop-two"]
    specs = config_mod.health_specs({})
    assert {"kind": "site", "url": "http://127.0.0.1:8202/api/health", "label": "site shop-two"} in specs
    sites.unregister("shop-two")
    assert sites.load() == []


@needs_node
def test_the_generated_site_serves_pages_and_a_health_snapshot(tmp_path: Path) -> None:
    port = _free_port()
    site = sites.scaffold("Live Test", tmp_path / "live", port=port)
    root = Path(site["path"])
    for script in ("server/server.mjs", "server/monitor.mjs"):
        assert subprocess.run([NODE, "--check", str(root / script)], capture_output=True).returncode == 0
    process = subprocess.Popen([NODE, "server/server.mjs"], cwd=root, env={"PORT": str(port), "PATH": "/usr/bin:/bin:/usr/local/bin"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 10
        while True:
            try:
                home = urllib.request.urlopen(base + "/", timeout=2).read().decode()
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        assert "Live Test" in home
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(base + "/missing-page", timeout=2)
        (root / "public-x").mkdir()
        (root / "public-x" / "secret.txt").write_text("nope", encoding="utf-8")
        for escape in ("/%2e%2e/server/server.mjs", "/%2e%2e/public-x/secret.txt"):
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(base + escape, timeout=2)
        with pytest.raises(urllib.error.HTTPError) as bad:
            urllib.request.urlopen(base + "/%E0%A4%A", timeout=2)
        assert bad.value.code == 400
        health = json.loads(urllib.request.urlopen(base + "/api/health", timeout=2).read())
        assert health["status"] == "live"
        assert health["traffic"]["requests"] >= 2
        assert health["traffic"]["byStatus"]["404"] == 3
        assert {"server", "traffic", "content", "storage", "memory", "checks", "errors"} <= set(health)
        assert all(check["ok"] for check in health["checks"])
        dashboard = urllib.request.urlopen(base + "/dashboard", timeout=2).read().decode()
        assert "Live Test" in dashboard
    finally:
        process.terminate()
        process.wait(timeout=5)


class _Health(BaseHTTPRequestHandler):
    body = b"{}"

    def log_message(self, *args):
        del args

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(type(self).body)


def _serve(body: dict):
    handler = type("H", (_Health,), {"body": json.dumps(body).encode()})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/api/health"


def test_the_sweep_reads_a_degraded_snapshot_not_just_the_status_code() -> None:
    httpd, url = _serve({"status": "degraded", "checks": [{"name": "Home page", "ok": False, "detail": "index.html missing"}]})
    try:
        [finding] = health.run_checks([{"kind": "site", "url": url, "label": "site demo"}])
    finally:
        httpd.shutdown()
    assert finding.severity is health.Severity.WARN
    assert "Home page" in finding.detail
    assert finding.check == "site demo"


def test_a_live_snapshot_is_ok_and_a_dead_site_is_critical() -> None:
    httpd, url = _serve({"status": "live", "checks": [{"name": "Home page", "ok": True, "detail": "ok"}]})
    try:
        [live] = health.run_checks([{"kind": "site", "url": url, "label": "site demo"}])
    finally:
        httpd.shutdown()
    assert live.severity is health.Severity.OK
    [dead] = health.run_checks([{"kind": "site", "url": "http://127.0.0.1:9/api/health", "label": "site gone"}])
    assert dead.severity is health.Severity.CRITICAL


def test_the_agent_can_create_a_site_inside_its_workspace(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops import session
    from faraday_ops.workbench.tools import ToolContext, ToolRegistry

    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ctx = ToolContext(workspace, session.Session(perms="manual"))
    registry = ToolRegistry()
    assert registry.spec("site_create").kind == "write"
    preview = registry.preview("site_create", {"name": "Agent Site", "path": "agent-site", "port": 8310}, ctx)
    assert preview.action == "write" and "dashboard.html" in preview.diff
    result = registry.call("site_create", {"name": "Agent Site", "path": "agent-site", "port": 8310}, ctx)
    assert result.ok, result.error
    assert (workspace / "agent-site" / "dashboard.html").is_file()
    assert [row["slug"] for row in sites.load()] == ["agent-site"]
    # A local model repeated the address as "hosted at"; the result says what is true.
    assert "nothing is running yet" in result.output
    assert "index.html" in registry.spec("site_create").description
    taken = registry.call("site_create", {"name": "Agent Site", "path": "other", "port": 8312}, ctx)
    assert not taken.ok and "choose another name" in taken.error
    assert not (workspace / "other").exists()
    escape = registry.call("site_create", {"name": "X", "path": "../x", "port": 8311}, ctx)
    assert not escape.ok


@needs_node
def test_the_dashboard_refuses_requests_forwarded_by_a_local_proxy(tmp_path: Path) -> None:
    port = _free_port()
    root = Path(sites.scaffold("Proxied", tmp_path / "p", port=port)["path"])
    process = subprocess.Popen([NODE, "server/server.mjs"], cwd=root, env={"PORT": str(port), "PATH": "/usr/bin:/bin"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 10
        while True:
            try:
                urllib.request.urlopen(base + "/", timeout=2)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        for header in ("X-Forwarded-For", "Forwarded", "CF-Connecting-IP", "X-Real-IP"):
            for path in ("/dashboard", "/api/health"):
                request = urllib.request.Request(base + path, headers={header: "203.0.113.9"})
                with pytest.raises(urllib.error.HTTPError) as refused:
                    urllib.request.urlopen(request, timeout=2)
                assert refused.value.code == 403, (header, path)
        assert urllib.request.urlopen(base + "/", timeout=2).status == 200
    finally:
        process.terminate()
        process.wait(timeout=5)


@needs_node
def test_a_hostile_site_name_stays_text(tmp_path: Path) -> None:
    name = "x`);process.exit(7);(` ${1+1} <b>bold</b> 100%"
    site = sites.scaffold(name, tmp_path / "hostile", port=8400)
    root = Path(site["path"])
    assert subprocess.run([NODE, "--check", str(root / "server" / "server.mjs")], capture_output=True).returncode == 0
    server = (root / "server" / "server.mjs").read_text()
    line = next(row for row in server.splitlines() if row.startswith("const SITE_NAME = "))
    # The name is one JSON string literal, so it is data, never code.
    assert json.loads(line.removeprefix("const SITE_NAME = ").removesuffix(";")) == name
    assert "`" not in server.splitlines()[0]
    page = (root / "public" / "index.html").read_text()
    assert "<b>bold</b>" not in page and "&lt;b&gt;" in page
    unit = (root / "deploy" / f"{site['slug']}.service").read_text()
    assert "100%%" in unit


@needs_node
def test_loopback_routes_check_the_host_header_and_send_hardening_headers(tmp_path: Path) -> None:
    import http.client

    port = _free_port()
    root = Path(sites.scaffold("Rebind", tmp_path / "r", port=port)["path"])
    process = subprocess.Popen([NODE, "server/server.mjs"], cwd=root, env={"PORT": str(port), "PATH": "/usr/bin:/bin"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)

        def fetch(path: str, host: str):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            conn.putrequest("GET", path, skip_host=True)
            conn.putheader("Host", host)
            conn.endheaders()
            response = conn.getresponse()
            response.read()
            headers = {k.lower(): v for k, v in response.getheaders()}
            conn.close()
            return response.status, headers

        for path in ("/api/health", "/dashboard"):
            assert fetch(path, "evil.example")[0] == 403, path
            assert fetch(path, f"evil.example:{port}")[0] == 403, path
            assert fetch(path, "127.0.0.1")[0] == 403, path  # wrong/absent port
            for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"):
                status, headers = fetch(path, host)
                assert status == 200, (path, host)
                assert headers["x-content-type-options"] == "nosniff"
                assert "default-src 'self'" in headers["content-security-policy"]
    finally:
        process.terminate()
        process.wait(timeout=5)


# -- review E18 ------------------------------------------------------------
def test_unit_quotes_paths_with_spaces(tmp_path: Path) -> None:
    site = sites.scaffold("Spacey", tmp_path / "my site", port=8330)
    unit = (Path(site["path"]) / "deploy" / "spacey.service").read_text()
    assert f'WorkingDirectory="{site["path"]}"' in unit
    assert 'ExecStart="' in unit


def test_template_keys_in_a_site_name_are_not_expanded(tmp_path: Path) -> None:
    site = sites.scaffold("Odd {{ROOT}} name", tmp_path / "odd", port=8331)
    page = (Path(site["path"]) / "public" / "index.html").read_text()
    assert "{{ROOT}}" in page
    assert str(site["path"]) not in page

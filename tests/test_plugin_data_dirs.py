"""Plugin data dirs: each plugin names one folder; core reads rosters, skills, MCP overlays and web scripts from it."""
from __future__ import annotations

import http.client
import socket
import threading
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from faraday_ops import agents, plugin_api, plugin_data
from faraday_ops.plugin_api import Plugin, PluginError


def _ep(name, plugin=None):
    def load():
        return plugin
    return SimpleNamespace(name=name, load=load)


def _minimal_agent_yaml() -> str:
    return """\
version: "1.0"
policy:
  unknown_task: "refuse"
  owner_only_tools: []
agents:
  demo-desk:
    display_name: "Demo Desk"
    kind: "model"
    model: "none"
    status: "active"
    persona_scope: ["nebula"]
    mandate: "demo"
    tools: [ops_health]
    skills: [demo-skill]
    escalation: "owner"
    max_attempts: 1
    tasks:
      - id: demo-task
        trigger: "test"
        tools: [ops_health]
        done_when: "done"
"""


@pytest.fixture()
def tmp_plugin_dir(tmp_path):
    d = tmp_path / "plugin-data"
    d.mkdir()
    return d


@pytest.fixture()
def active_plugin(tmp_plugin_dir):
    """Register a single plugin that calls host.data_dir(tmp_plugin_dir)."""
    def setup(host):
        host.data_dir(tmp_plugin_dir)
    registry = plugin_api.load_plugins({}, entry_points=[_ep("testplug", Plugin("testplug", setup))])
    plugin_api.set_active(registry)
    yield tmp_plugin_dir
    plugin_api.set_active(None)


# ---------------------------------------------------------------------------
# host.data_dir basics
# ---------------------------------------------------------------------------

def test_data_dir_must_be_an_existing_folder(tmp_path):
    registry = plugin_api.Registry()
    host = plugin_api.PluginHost("testplug", registry)
    with pytest.raises(PluginError):
        host.data_dir(tmp_path / "missing")
    a_file = tmp_path / "afile.txt"
    a_file.write_text("x")
    with pytest.raises(PluginError):
        host.data_dir(a_file)


def test_a_plugin_has_one_data_dir(tmp_path):
    d1 = tmp_path / "d1"
    d1.mkdir()
    d2 = tmp_path / "d2"
    d2.mkdir()
    registry = plugin_api.Registry()
    host = plugin_api.PluginHost("testplug", registry)
    host.data_dir(d1)
    with pytest.raises(PluginError):
        host.data_dir(d2)
    assert any("data_dir" in c or "testplug" in c for c in host.conflicts)


def test_roots_follow_plugin_name_order(tmp_path):
    da = tmp_path / "a-data"
    da.mkdir()
    db = tmp_path / "b-data"
    db.mkdir()

    def setup_a(host):
        host.data_dir(da)

    def setup_b(host):
        host.data_dir(db)

    registry = plugin_api.load_plugins(
        {}, entry_points=[_ep("b", Plugin("b", setup_b)), _ep("a", Plugin("a", setup_a))]
    )
    plugin_api.set_active(registry)
    roots = plugin_data.roots()
    assert roots == [da.resolve(), db.resolve()]
    plugin_api.set_active(None)


# ---------------------------------------------------------------------------
# roster overlay
# ---------------------------------------------------------------------------

def test_the_default_roster_gains_a_plugin_agent(active_plugin):
    (active_plugin / "agents.yaml").write_text(_minimal_agent_yaml())
    roster = agents.load_roster()
    assert "demo-desk" in roster.agents
    # core agents still present
    core_roster = agents.load_roster()
    for name in core_roster.agents:
        assert name in roster.agents


def test_a_custom_roster_path_gets_no_plugin_agents(active_plugin):
    (active_plugin / "agents.yaml").write_text(_minimal_agent_yaml())
    # Write a copy of the core roster to tmp_path
    core_path = Path(agents.DEFAULT_ROSTER)
    custom = Path(str(core_path) + ".custom")
    custom.write_text(core_path.read_text(encoding="utf-8"))
    try:
        roster = agents.load_roster(custom)
        assert "demo-desk" not in roster.agents
    finally:
        custom.unlink(missing_ok=True)


def test_a_sibling_shop_roster_file_is_ignored(tmp_path):
    # Copy core roster to tmp_path/agents.yaml
    core_path = Path(agents.DEFAULT_ROSTER)
    custom = tmp_path / "agents.yaml"
    custom.write_text(core_path.read_text(encoding="utf-8"))
    # Write the old-style shop overlay beside it
    overlay = tmp_path / "agents.shop.yaml"
    overlay.write_text(_minimal_agent_yaml())

    def setup(host):
        host.site_extension("shop", description="Shop", label="shop")

    registry = plugin_api.load_plugins({}, entry_points=[_ep("shopplug", Plugin("shopplug", setup))])
    plugin_api.set_active(registry)
    try:
        roster = agents.load_roster(custom)
        assert "demo-desk" not in roster.agents
    finally:
        plugin_api.set_active(None)


# ---------------------------------------------------------------------------
# skill_path
# ---------------------------------------------------------------------------

def test_skill_path_falls_back_to_a_plugin_skills_folder(active_plugin):
    skill_dir = active_plugin / "skills" / "demo-desk"
    skill_dir.mkdir(parents=True)
    (skill_dir / "demo-skill.md").write_text("---\nskill: demo-skill\n---\nbody\n")
    path = agents.skill_path("demo-desk", "demo-skill")
    assert path == (skill_dir / "demo-skill.md").resolve()
    # A core skill still resolves to the core file
    core_roster = agents.load_roster()
    for agent_name, agent in core_roster.agents.items():
        for skill in agent.skills:
            p = agents.skill_path(agent_name, skill)
            assert p.exists(), f"core skill {agent_name}/{skill} not found at {p}"


# ---------------------------------------------------------------------------
# lint
# ---------------------------------------------------------------------------

def test_lint_scans_plugin_skill_files(active_plugin):
    skill_dir = active_plugin / "skills" / "demo-desk"
    skill_dir.mkdir(parents=True)
    (skill_dir / "stray.md").write_text("---\nskill: stray\n---\nbody\n")
    (active_plugin / "agents.yaml").write_text(_minimal_agent_yaml())
    roster = agents.load_roster()
    problems = agents.lint(roster)
    assert any("stray" in p and "not declared" in p for p in problems)
    # When skills_dir is given explicitly, plugin folders are not scanned
    problems2 = agents.lint(roster, skills_dir=Path(agents.SKILLS_DIR))
    assert not any("stray" in p for p in problems2)


# ---------------------------------------------------------------------------
# MCP overlay
# ---------------------------------------------------------------------------

def test_an_mcp_overlay_from_a_plugin_patches_a_server(tmp_path):
    from faraday_ops.workbench.mcp import McpManager

    repo = tmp_path / "repo"
    (repo / "config").mkdir(parents=True)
    reg = repo / "config" / "mcp_servers.yaml"
    reg.write_text('version: "1"\nservers:\n  a:\n    command: ["/bin/a"]\n')

    plug_dir = tmp_path / "plug"
    plug_dir.mkdir()
    (plug_dir / "mcp_servers.yaml").write_text("servers:\n  a:\n    share: true\n")

    def setup(host):
        host.data_dir(plug_dir)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("mcpplug", Plugin("mcpplug", setup))])
    plugin_api.set_active(registry)
    try:
        mgr = McpManager(config_path=reg, repo_root=repo)
        servers = mgr._load()
        assert servers["a"].share is True
    finally:
        plugin_api.set_active(None)


def test_a_sibling_mcp_shop_file_is_ignored(tmp_path):
    from faraday_ops.workbench.mcp import McpManager

    repo = tmp_path / "repo"
    (repo / "config").mkdir(parents=True)
    reg = repo / "config" / "mcp_servers.yaml"
    reg.write_text('version: "1"\nservers:\n  a:\n    command: ["/bin/a"]\n')
    # Old-style shop file beside the registry
    (repo / "config" / "mcp_servers.shop.yaml").write_text("servers:\n  a:\n    share: true\n")

    mgr = McpManager(config_path=reg, repo_root=repo)
    servers = mgr._load()
    assert servers["a"].share is False


# ---------------------------------------------------------------------------
# plugin_data.web_file
# ---------------------------------------------------------------------------

def test_plugin_web_file_serves_only_scripts_under_views(active_plugin):
    views = active_plugin / "web" / "views"
    views.mkdir(parents=True)
    (views / "demo-tab.js").write_text("// demo\n")
    (views / "demo-tab.txt").write_text("not served\n")
    other = active_plugin / "web" / "other"
    other.mkdir(parents=True)
    (other / "demo-tab.js").write_text("// other\n")

    assert plugin_data.web_file("views/demo-tab.js") == (views / "demo-tab.js").resolve()
    assert plugin_data.web_file("views/../../secret.js") is None
    assert plugin_data.web_file("views/missing.js") is None
    assert plugin_data.web_file("views/demo-tab.txt") is None
    assert plugin_data.web_file("other/demo-tab.js") is None
    assert plugin_data.web_file("/absolute/path.js") is None

    # Symlink outside web/ gives None
    link = views / "escape.js"
    try:
        link.symlink_to(active_plugin / "web" / ".." / "web" / ".." / "secret.js")
    except OSError:
        pass  # symlinks may not be supported; skip this sub-check
    if link.is_symlink():
        assert plugin_data.web_file("views/escape.js") is None


# ---------------------------------------------------------------------------
# workbench host serves plugin views
# ---------------------------------------------------------------------------

class _Upstream:
    def __init__(self, sock_path: Path) -> None:
        self.sock_path = sock_path
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(str(sock_path))
        self._server.listen(8)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            with conn:
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                payload = json.dumps({"ok": True}).encode()
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    + f"Content-Length: {len(payload)}\r\n".encode()
                    + b"\r\n"
                    + payload
                )

    def close(self) -> None:
        self._server.close()


def _request(port, method, path, *, cookie=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    sent = {"Host": f"127.0.0.1:{port}"}
    if cookie:
        sent["Cookie"] = f"faraday_workbench={cookie}"
    conn.request(method, path, headers=sent)
    response = conn.getresponse()
    body = response.read()
    headers_out = {name.lower(): value for name, value in response.getheaders()}
    conn.close()
    return response.status, headers_out, body


def test_the_host_serves_a_plugin_view_when_core_has_none(tmp_path):
    from faraday_ops.workbench import host as host_mod

    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "index.html").write_text("<!doctype html><html></html>")
    views = bundle / "views"
    views.mkdir()
    (views / "core.js").write_text("// core\n")

    plug_dir = tmp_path / "plug"
    plug_dir.mkdir()
    plug_views = plug_dir / "web" / "views"
    plug_views.mkdir(parents=True)
    (plug_views / "demo-tab.js").write_text("// plugin demo\n")
    (plug_views / "core.js").write_text("// plugin shadow\n")

    def setup(host):
        host.data_dir(plug_dir)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("webplug", Plugin("webplug", setup))])
    plugin_api.set_active(registry)

    upstream = _Upstream(tmp_path / "c.sock")
    token = tmp_path / "c.token"
    token.write_text("tok\n")
    instance = host_mod.WorkbenchHost(
        app_root=bundle, socket_path=upstream.sock_path, token_path=token
    )
    instance.start()
    try:
        # Grant session cookie
        status, headers, _ = _request(instance.port, "GET", f"/faraday/?k={instance.nonce}")
        cookie = None
        for h in headers.get("set-cookie", "").split(";"):
            if "faraday_workbench=" in h:
                cookie = h.strip().split("=", 1)[1]
        assert cookie is not None

        status, headers, body = _request(
            instance.port, "GET", "/faraday/assets/views/demo-tab.js", cookie=cookie
        )
        assert status == 200
        assert "text/javascript" in headers.get("content-type", "")
        assert b"plugin demo" in body

        # Core file wins even if plugin also has one
        status, headers, body = _request(
            instance.port, "GET", "/faraday/assets/views/core.js", cookie=cookie
        )
        assert status == 200
        assert b"core" in body

        # Missing file is 404
        status, _, _ = _request(
            instance.port, "GET", "/faraday/assets/views/nope.js", cookie=cookie
        )
        assert status == 404
    finally:
        instance.close()
        upstream.close()
        plugin_api.set_active(None)


def test_skills_discovers_skills_from_plugin_data_dir(tmp_path):
    """skills.roots/list_skills/find discover skills under a plugin's data_dir/skills."""
    from faraday_ops import skills

    plug_dir = tmp_path / "plug"
    pkg_skill = plug_dir / "skills" / "demo-suite"
    pkg_skill.mkdir(parents=True)
    (pkg_skill / "SKILL.md").write_text(
        "---\nname: demo-suite\ndescription: Demo workflow\n---\n\n# Demo Suite\n\nBody.\n",
        encoding="utf-8",
    )
    agent_skill = plug_dir / "skills" / "builder"
    agent_skill.mkdir(parents=True)
    (agent_skill / "demo-task.md").write_text(
        "---\nskill: demo-task\nagent: builder\ntasks: [demo_t]\nstop_when: done\n---\n\n# Demo Task\n\nSteps.\n",
        encoding="utf-8",
    )

    def setup(host):
        host.data_dir(plug_dir)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("skillsplug", Plugin("skillsplug", setup))])
    plugin_api.set_active(registry)
    try:
        roots = skills.roots(None)
        assert ("plugin", plug_dir / "skills") in roots
        found_suite = skills.find(None, "demo-suite")
        assert found_suite is not None
        assert found_suite.name == "demo-suite"
        assert found_suite.source == "plugin"
        found_agent = skills.find(None, "builder/demo-task")
        assert found_agent is not None
        assert found_agent.agent == "builder"
        assert found_agent.source == "plugin"
    finally:
        plugin_api.set_active(None)
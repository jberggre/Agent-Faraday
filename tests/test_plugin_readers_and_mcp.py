"""Tests for plugin readers: web_tab, health, job, ops_gateway, MCP overlay."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from faraday_ops import agents, doctor, gateway, plugin_api, plugin_data
from faraday_ops.jobs import runner as jobs_runner
from faraday_ops.plugin_api import Plugin
from faraday_ops.workbench.mcp import McpManager


def _ep(name, plugin=None):
    def load():
        return plugin
    return SimpleNamespace(name=name, load=load)


# ---------------------------------------------------------------------------
# test_web_tab_static_assets_and_bootstrap_metadata_are_served
# ---------------------------------------------------------------------------

def test_web_tab_static_assets_and_bootstrap_metadata_are_served(tmp_path):
    tab_dir = tmp_path / "tab-static"
    tab_dir.mkdir()
    (tab_dir / "index.js").write_text("// demo tab script\n", encoding="utf-8")

    def setup(host):
        host.web_tab("demo-tab", "Demo Tab", tab_dir, api=lambda payload: {"echo": payload})

    registry = plugin_api.load_plugins({}, entry_points=[_ep("webplug", Plugin("webplug", setup))])
    plugin_api.set_active(registry)
    try:
        # Verify bootstrap metadata via plugin_data.web_tabs()
        tabs = plugin_data.web_tabs()
        assert len(tabs) == 1
        assert tabs[0]["id"] == "demo-tab"
        assert tabs[0]["title"] == "Demo Tab"
        assert tabs[0]["plugin"] == "webplug"
        assert tabs[0]["has_api"] is True

        # Verify web_tab_file resolves correctly
        resolved = plugin_data.web_tab_file("demo-tab", "index.js")
        assert resolved is not None
        assert resolved.is_file()
        assert resolved.read_text(encoding="utf-8") == "// demo tab script\n"

        # Traversal attempt should fail
        assert plugin_data.web_tab_file("demo-tab", "../secret.txt") is None

        # Non-existent file should fail
        assert plugin_data.web_tab_file("demo-tab", "missing.js") is None

        # Non-existent tab should fail
        assert plugin_data.web_tab_file("no-such-tab", "index.js") is None

        # Verify WorkbenchService.bootstrap() exposes plugin_tabs metadata
        from faraday_ops.workbench.service import WorkbenchService
        svc = WorkbenchService({"paths": {"data_dir": str(tmp_path / "svc-data")}})
        boot = svc.bootstrap()
        assert any(t["id"] == "demo-tab" and t["title"] == "Demo Tab" for t in boot["plugin_tabs"])

        # Verify WorkbenchHost serves /faraday/plugin-tabs/<tab_id>/<asset> and blocks traversal
        import http.client
        from faraday_ops.workbench import host as host_mod
        bundle = tmp_path / "bundle"
        bundle.mkdir()
        (bundle / "index.html").write_text("<html></html>", encoding="utf-8")
        sock = tmp_path / "missing.sock"
        tok = tmp_path / "tok"
        tok.write_text("t", encoding="utf-8")
        srv = host_mod.WorkbenchHost(app_root=bundle, socket_path=sock, token_path=tok)
        srv.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
            conn.request("GET", f"/faraday/?k={srv.nonce}", headers={"Host": f"127.0.0.1:{srv.port}"})
            resp = conn.getresponse()
            resp.read()
            cookie = resp.getheader("Set-Cookie").split(";", 1)[0]
            conn.request("GET", "/faraday/plugin-tabs/demo-tab/index.js", headers={"Host": f"127.0.0.1:{srv.port}", "Cookie": cookie})
            ok_resp = conn.getresponse()
            ok_body = ok_resp.read()
            assert ok_resp.status == 200
            assert ok_body == b"// demo tab script\n"
            conn.request("GET", "/faraday/plugin-tabs/demo-tab/../secret.txt", headers={"Host": f"127.0.0.1:{srv.port}", "Cookie": cookie})
            bad_resp = conn.getresponse()
            bad_resp.read()
            assert bad_resp.status == 404
            conn.close()
        finally:
            srv.close()
    finally:
        plugin_api.set_active(None)


# ---------------------------------------------------------------------------
# test_doctor_runs_plugin_health_checks
# ---------------------------------------------------------------------------

def test_doctor_runs_plugin_health_checks():
    def setup(host):
        host.health("demo_probe", lambda: {"ok": False, "detail": "demo offline"})
        host.health("ok_probe", lambda: {"ok": True, "detail": "ready"})

        def crashing_probe():
            raise RuntimeError("boom")

        host.health("crash_probe", crashing_probe)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("healthplug", Plugin("healthplug", setup))])
    plugin_api.set_active(registry)
    try:
        # Stub all core probes to pass
        probes = {name: (lambda: (True, "ok")) for name in doctor.PROBES}
        report = doctor.run_doctor({}, probes=probes)

        # Find plugin checks in report
        plugin_checks = [c for c in report["checks"] if c["name"].startswith("plugin:")]
        assert len(plugin_checks) == 3

        # Check demo_probe
        demo_check = next(c for c in plugin_checks if "demo_probe" in c["name"])
        assert demo_check["ok"] is False
        assert demo_check["detail"] == "demo offline"
        assert demo_check["required"] is False

        # Check ok_probe
        ok_check = next(c for c in plugin_checks if "ok_probe" in c["name"])
        assert ok_check["ok"] is True
        assert ok_check["detail"] == "ready"
        assert ok_check["required"] is False

        # Check crash_probe (should be caught, not crash run_doctor)
        crash_check = next(c for c in plugin_checks if "crash_probe" in c["name"])
        assert crash_check["ok"] is False
        assert "boom" in crash_check["detail"] or "RuntimeError" in crash_check["detail"]
        assert crash_check["required"] is False
    finally:
        plugin_api.set_active(None)


# ---------------------------------------------------------------------------
# test_jobs_runner_ticks_due_plugin_jobs
# ---------------------------------------------------------------------------

def test_jobs_runner_ticks_due_plugin_jobs(tmp_path):
    call_count = {"n": 0}

    def demo_job_fn():
        call_count["n"] += 1

    def setup(host):
        host.job("demo_job", demo_job_fn, interval_s=60.0)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("jobplug", Plugin("jobplug", setup))])
    plugin_api.set_active(registry)
    try:
        cfg = {"paths": {"data_dir": str(tmp_path)}}

        # First tick at t0: job should run once
        t0 = datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC)
        jobs_runner.tick_scheduled_jobs(cfg, now=t0)
        assert call_count["n"] == 1

        # Verify plugin_job_runs.json was created
        runs_path = tmp_path / "plugin_job_runs.json"
        assert runs_path.exists()
        runs_data = json.loads(runs_path.read_text(encoding="utf-8"))
        assert "demo_job" in runs_data
        assert runs_data["demo_job"] == t0.isoformat()

        # Second tick at t0 + 10s: job should NOT run again (interval is 60s)
        t1 = t0 + timedelta(seconds=10)
        jobs_runner.tick_scheduled_jobs(cfg, now=t1)
        assert call_count["n"] == 1  # Still 1, not 2

        # Third tick at t0 + 61s: job should run again
        t2 = t0 + timedelta(seconds=61)
        jobs_runner.tick_scheduled_jobs(cfg, now=t2)
        assert call_count["n"] == 2

        # Verify second run recorded
        runs_data2 = json.loads(runs_path.read_text(encoding="utf-8"))
        assert "demo_job" in runs_data2
        assert runs_data2["demo_job"] == t2.isoformat()
    finally:
        plugin_api.set_active(None)


# ---------------------------------------------------------------------------
# test_ops_gateway_uses_provided_not_direct_import
# ---------------------------------------------------------------------------

def test_ops_gateway_uses_provided_not_direct_import():
    # Test with fake ops_gateway provided
    fake_gw = SimpleNamespace(
        TOOLS=("demo_gw_tool",),
        ops_brief=lambda persona="nebula": {"text": f"gw:{persona}"}
    )
    fake_shop = SimpleNamespace(GATEWAY_REQUIRES=())

    def setup(host):
        host.provide("ops_gateway", fake_gw)
        host.provide("shop_site", fake_shop)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("gwplug", Plugin("gwplug", setup))])
    plugin_api.set_active(registry)
    try:
        # Verify agents.default_known_tools() includes demo_gw_tool
        tools = agents.default_known_tools()
        assert "demo_gw_tool" in tools

        # Verify gateway.live_facts() returns the brief
        facts = gateway.live_facts({})
        assert facts == "gw:nebula"
    finally:
        plugin_api.set_active(None)

    # Test with empty registry (no ops_gateway provided)
    plugin_api.set_active(None)
    try:
        # agents.default_known_tools() should return core + GATEWAY_TOOLS
        tools = agents.default_known_tools()
        # Should have core tools but NOT demo_gw_tool
        assert "demo_gw_tool" not in tools
        # Should have GATEWAY_TOOLS
        for tool in agents.GATEWAY_TOOLS:
            assert tool in tools

        # gateway.live_facts() should return "" without raising
        facts = gateway.live_facts({})
        assert facts == ""
    finally:
        plugin_api.set_active(None)


# ---------------------------------------------------------------------------
# test_plugin_mcp_overlay_can_add_new_server_while_core_wins_patch_rules
# ---------------------------------------------------------------------------

def test_plugin_mcp_overlay_can_add_new_server_while_core_wins_patch_rules(tmp_path):
    repo = tmp_path / "repo"
    (repo / "config").mkdir(parents=True)
    reg = repo / "config" / "mcp_servers.yaml"
    reg.write_text('version: "1"\nservers:\n  a:\n    command: ["/bin/a"]\n')

    plug_dir = tmp_path / "plug"
    plug_dir.mkdir()
    # Plugin overlay patches server "a" AND adds new server "ops_gateway"
    (plug_dir / "mcp_servers.yaml").write_text(
        "servers:\n"
        "  a:\n"
        "    share: true\n"
        "  ops_gateway:\n"
        "    command: ['/bin/gw']\n"
        "    tools: ['t1']\n"
    )

    def setup(host):
        host.data_dir(plug_dir)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("mcpplug", Plugin("mcpplug", setup))])
    plugin_api.set_active(registry)
    try:
        mgr = McpManager(config_path=reg, repo_root=repo)
        servers = mgr._load()

        # Verify server "a" was patched
        assert "a" in servers
        assert servers["a"].share is True

        # Verify new server "ops_gateway" was added
        assert "ops_gateway" in servers
        assert servers["ops_gateway"].command == ("/bin/gw",)
        assert servers["ops_gateway"].tools == frozenset({"t1"})
    finally:
        plugin_api.set_active(None)
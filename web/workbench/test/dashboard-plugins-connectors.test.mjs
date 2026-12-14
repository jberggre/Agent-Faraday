import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";
import {
  DASHBOARD_SECTIONS,
  dashboardSection,
  renderDashboardConnectors,
  renderDashboardPlugins,
} from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";

test("dashboard routes recognize #/dashboard/plugins and #/dashboard/connectors", () => {
  assert.equal(dashboardSection("plugins"), "plugins");
  assert.equal(dashboardSection("connectors"), "connectors");
  assert.deepEqual(parseAppRoute("#/dashboard/plugins"), { tab: "dashboard", project: "", section: "plugins" });
  assert.deepEqual(parseAppRoute("#/dashboard/connectors"), { tab: "dashboard", project: "", section: "connectors" });
  assert.equal(appRouteHash({ tab: "dashboard", section: "plugins" }), "#/dashboard/plugins");
  assert.equal(appRouteHash({ tab: "dashboard", section: "connectors" }), "#/dashboard/connectors");
  assert.ok(DASHBOARD_SECTIONS.some(([id]) => id === "plugins"));
  assert.ok(DASHBOARD_SECTIONS.some(([id]) => id === "connectors"));
});

test("renderDashboardPlugins and renderDashboardConnectors render inside renderShell", () => {
  const plugins = {
    at: "2026-12-04T19:00:00Z",
    plugins: [{ id: "demo-plug", name: "Demo Plugin", version: "1.0.0", kind: "mcp", enabled: false, healthy: true, permissions: ["read"] }],
  };
  const plugHtml = renderDashboardPlugins({ plugins, selected: "demo-plug" });
  assert.match(plugHtml, /fa-dash-workbench/);
  assert.match(plugHtml, /Demo Plugin/);
  assert.match(plugHtml, /id="fw-plugin-install-form"/);

  const shellPlug = renderShell({
    route: { tab: "dashboard", project: "", section: "plugins" },
    wbPlugins: plugins,
    wbPluginSelected: "demo-plug",
  });
  assert.match(shellPlug, /aria-label="Plugins"/);
  assert.match(shellPlug, /Demo Plugin/);

  const connectors = {
    at: "2026-12-04T19:00:00Z",
    rows: [{ id: "github", name: "GitHub", kind: "mcp", state: "needs_setup", can_install: true, installed: false, needs: ["GITHUB_TOKEN"], missing_env: ["GITHUB_TOKEN"] }],
  };
  const connHtml = renderDashboardConnectors({ connectors });
  assert.match(connHtml, /fa-dash-workbench/);
  assert.match(connHtml, /data-action="connector-install" data-connector="github"/);
  assert.match(connHtml, /data-action="connector-save-secret" data-env="GITHUB_TOKEN"/);

  const shellConn = renderShell({
    route: { tab: "dashboard", project: "", section: "connectors" },
    wbConnectors: connectors,
  });
  assert.match(shellConn, /aria-label="Connectors"/);
  assert.match(shellConn, /GITHUB_TOKEN/);
});

test("controller manages plugin install/enable/disable/remove and connector install/secret save", async () => {
  const calls = [];
  const state = { route: { tab: "dashboard", project: "", section: "plugins" } };
  const api = {
    async get(path) {
      calls.push({ method: "GET", path });
      if (path === "/workbench/plugins") {
        return { plugins: [{ id: "demo-plug", name: "Demo", enabled: false, healthy: true }] };
      }
      if (path === "/connectors") {
        return { rows: [{ id: "github", state: "ready", can_install: true, installed: true }] };
      }
      return {};
    },
    async post(path, body) {
      calls.push({ method: "POST", path, body });
      return { ok: true, id: body.id || "demo-plug" };
    },
  };
  const ctl = createDashboardWorkbenchController({
    state,
    api,
    render: () => {},
    confirm: () => true,
  });

  assert.equal(ctl.handles("plugins"), true);
  assert.equal(ctl.handles("connectors"), true);

  await ctl.loadSection("plugins");
  assert.equal(state.wbPlugins.plugins.length, 1);

  await ctl.installPlugin("/tmp/local-plugin");
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/plugins/install" && c.body.path === "/tmp/local-plugin"));

  await ctl.togglePlugin("demo-plug", "enable");
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/plugins/demo-plug/enable"));

  await ctl.removePlugin("demo-plug");
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/plugins/demo-plug/remove"));

  await ctl.loadSection("connectors");
  assert.equal(state.wbConnectors.rows.length, 1);

  await ctl.installConnector("github");
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/connectors/install" && c.body.id === "github"));

  await ctl.saveConnectorSecret("GITHUB_TOKEN", "secret-val");
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/connectors/secret" && c.body.env === "GITHUB_TOKEN"));
});

test("plugin and connector action failures populate error fields rather than green notices", async () => {
  const state = { route: { tab: "dashboard", project: "", section: "plugins" } };
  const api = {
    async get(path) {
      if (path === "/workbench/plugins") return { plugins: [] };
      if (path === "/connectors") return { rows: [] };
      return {};
    },
    async post(path) {
      throw new Error(`boom at ${path}`);
    },
  };
  const ctl = createDashboardWorkbenchController({
    state,
    api,
    render: () => {},
    confirm: () => true,
  });

  await ctl.installPlugin("/bad/path");
  assert.match(state.wbPluginsError, /boom at \/workbench\/plugins\/install/);
  assert.equal(state.wbPluginsNotice, "");

  await ctl.togglePlugin("demo-plug", "enable");
  assert.match(state.wbPluginsError, /boom at \/workbench\/plugins\/demo-plug\/enable/);
  assert.equal(state.wbPluginsNotice, "");

  await ctl.removePlugin("demo-plug");
  assert.match(state.wbPluginsError, /boom at \/workbench\/plugins\/demo-plug\/remove/);
  assert.equal(state.wbPluginsNotice, "");

  await ctl.installConnector("github");
  assert.match(state.wbConnectorsError, /boom at \/connectors\/install/);
  assert.equal(state.wbConnectorsNotice, "");

  await ctl.saveConnectorSecret("GITHUB_TOKEN", "val");
  assert.match(state.wbConnectorsError, /boom at \/workbench\/connectors\/secret/);
  assert.equal(state.wbConnectorsNotice, "");
});

test("Plugins marketplace and installed tabs render curated addons, community directories, and tool scan", async () => {
  const addons = {
    items: [
      { id: "connector:github", kind: "connector", name: "GitHub", publisher: "Faraday", group: "code", state: "off", summary: "Repos & PRs", can: ["issues"], needs: ["GITHUB_TOKEN"], details: { license: "MIT" } },
      { id: "connector:fs", kind: "connector", name: "Filesystem", publisher: "Faraday", group: "files", state: "built_in", summary: "Read workspace", can: ["files"], needs: [], details: {} },
    ],
  };
  const directories = {
    directories: [{ id: "claude", name: "Claude's", count: 1, failed: "" }],
    results: [
      { key: "https://github.com/acme/mcp-tool#", name: "Acme MCP", publisher: "Acme", summary: "Community MCP bridge", in: ["claude", "copilot"], license: "MIT", commit: "a".repeat(40), parts: { connections: true, skills: true } },
    ],
  };
  const marketHtml = renderDashboardPlugins({
    plugins: { plugins: [{ id: "demo-plug", name: "Demo Plugin", enabled: true, healthy: true }] },
    addons,
    directories,
    tab: "marketplace",
    selectedItem: { kind: "directory", id: "https://github.com/acme/mcp-tool#" },
    dirDetail: { entry: directories.results[0], license: "MIT", connections: [{ name: "acme-mcp", command: "npx acme-mcp" }], skills: [{ name: "acme-skill", summary: "Helper skill" }] },
    dirTicked: { connections: ["acme-mcp"], skills: ["acme-skill"] },
  });
  assert.match(marketHtml, /Verified &amp; Built-in Integrations/);
  assert.match(marketHtml, /Community Marketplace Directories/);
  assert.match(marketHtml, /Acme MCP/);
  assert.match(marketHtml, /id="fw-dir-parts-form"/);

  const installedHtml = renderDashboardPlugins({
    plugins: { plugins: [{ id: "demo-plug", name: "Demo Plugin", version: "1.0.0", kind: "mcp", enabled: true, healthy: true, permissions: ["mcp:read"] }] },
    addons,
    directories,
    tab: "installed",
    tools: [{ tool: "claude", name: "Claude Code", plugins: [{ name: "context7", on: true, version: "1.2.0" }], connections: [] }],
  });
  assert.match(installedHtml, /Installed in Faraday/);
  assert.match(installedHtml, /Installed in other AI tools/);
  assert.match(installedHtml, /context7/);

  const calls = [];
  const state = { route: { tab: "dashboard", project: "", section: "plugins" } };
  const api = {
    async get(path, params) {
      calls.push({ method: "GET", path, params });
      if (path === "/workbench/plugins") return { plugins: [] };
      if (path === "/addons") return addons;
      if (path === "/addons/directories") return directories;
      return {};
    },
    async post(path, body) {
      calls.push({ method: "POST", path, body });
      if (path === "/addons/directories/refresh") return { ok: true, directories: directories.directories };
      if (path === "/addons/directories/fetch") return { ok: true, entry: directories.results[0], connections: [{ name: "acme-mcp" }], skills: [] };
      if (path === "/addons/directories/install") return { ok: true, results: [{ kind: "connection", name: "acme-mcp", state: "added" }] };
      if (path === "/addons/tools") return { ok: true, tools: [{ tool: "claude", plugins: [] }] };
      return { ok: true };
    },
  };
  const ctl = createDashboardWorkbenchController({ state, api, render: () => {}, confirm: () => true });
  await ctl.loadSection("plugins");
  assert.equal(state.wbPluginsAddons.items.length, 2);
  assert.equal(state.wbPluginsDirectories.results.length, 1);

  await ctl.syncDirectories();
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/addons/directories/refresh"));

  await ctl.fetchDirectoryEntry(directories.results[0].key, directories.results[0].commit);
  assert.deepEqual(state.wbPluginsDirTicked.connections, ["acme-mcp"]);

  await ctl.installDirectoryParts(directories.results[0].key, directories.results[0].commit);
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/addons/directories/install" && c.body.connections[0] === "acme-mcp"));

  await ctl.scanToolAddons();
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/addons/tools"));
  assert.equal(state.wbPluginsTools.length, 1);
});

import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";
import { DASHBOARD_SECTIONS, dashboardSection, renderDashboardMcp } from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";

test("dashboard routes recognize #/dashboard/mcp", () => {
  assert.equal(dashboardSection("mcp"), "mcp");
  assert.deepEqual(parseAppRoute("#/dashboard/mcp"), { tab: "dashboard", project: "", section: "mcp" });
  assert.equal(appRouteHash({ tab: "dashboard", section: "mcp" }), "#/dashboard/mcp");
  assert.ok(DASHBOARD_SECTIONS.some(([id]) => id === "mcp"));
});

test("renderDashboardMcp and renderShell render the MCP registry and read-only tool call form", () => {
  const mcp = {
    version: 1,
    at: "2026-12-04T19:00:00Z",
    servers: [{ id: "verifier", command: ["python", "mcp_servers/verifier_gate.py"], enabled: true, agents: ["builder"], tools_cached: 1 }],
  };
  const tools = {
    tools: [{ name: "check_syntax", read_only: true, description: "Validate syntax", input_schema: { type: "object" } }],
  };
  const html = renderDashboardMcp({
    mcp,
    selected: "verifier",
    server: mcp.servers[0],
    tools,
    tool: "check_syntax",
    argumentsText: '{"path":"a.py"}',
  });
  assert.match(html, /fa-dash-workbench/);
  assert.match(html, /MCP registry/);
  assert.match(html, /data-action="mcp-health" data-server="verifier"/);
  assert.match(html, /id="fw-mcp-call-form"/);
  assert.match(html, /check_syntax/);

  const shellHtml = renderShell({
    route: { tab: "dashboard", project: "", section: "mcp" },
    wbMcp: mcp,
    wbMcpSelected: "verifier",
    wbMcpTools: tools,
    wbMcpTool: "check_syntax",
  });
  assert.match(shellHtml, /aria-label="MCP"/);
  assert.match(shellHtml, /check_syntax/);
});

test("dashboard workbench controller loads MCP registry, checks health, inspects tools, and calls read-only tools", async () => {
  const calls = [];
  let renders = 0;
  const state = { route: { tab: "dashboard", project: "", section: "mcp" } };
  const api = {
    async get(path, params) {
      calls.push({ method: "GET", path, params });
      if (path === "/workbench/mcp") {
        return { servers: [{ id: "verifier", command: ["python"], enabled: true }] };
      }
      if (path === "/workbench/mcp/verifier/health") {
        return { server: "verifier", healthy: true, status: "ok", latency_ms: 12 };
      }
      if (path === "/workbench/mcp/verifier/tools") {
        return { tools: [{ name: "check_syntax", read_only: true }] };
      }
      throw new Error(`unexpected GET ${path}`);
    },
    async post(path, body) {
      calls.push({ method: "POST", path, body });
      return { tool: body.tool, success: true, result: { text: "ok" } };
    },
  };
  const ctl = createDashboardWorkbenchController({ state, api, render: () => { renders += 1; } });

  await ctl.loadSection("mcp");
  assert.equal(state.wbMcp.servers.length, 1);

  await ctl.checkMcpHealth("verifier");
  assert.equal(state.wbMcpHealth.healthy, true);

  await ctl.inspectMcpServer("verifier", true);
  assert.equal(state.wbMcpSelected, "verifier");
  assert.equal(state.wbMcpTool, "check_syntax");
  assert.ok(calls.some((c) => c.path === "/workbench/mcp/verifier/tools" && c.params?.refresh === "1"));

  // Invalid JSON must be rejected before calling API.
  await ctl.callMcpTool("verifier", "check_syntax", "not-json");
  assert.match(state.wbMcpCallError, /JSON/i);
  assert.equal(calls.filter((c) => c.method === "POST").length, 0);

  // Valid JSON object posts to /workbench/mcp/<id>/call.
  await ctl.callMcpTool("verifier", "check_syntax", '{"file":"x.py"}');
  assert.equal(state.wbMcpCallError, "");
  assert.equal(state.wbMcpCall.success, true);
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/mcp/verifier/call" && c.body.tool === "check_syntax"));
  assert.ok(renders >= 4);
});

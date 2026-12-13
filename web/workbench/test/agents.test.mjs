import test from "node:test";
import assert from "node:assert/strict";

import { parseHash } from "../router.js";
import { renderMcp } from "../views/mcp.js";

const mcp = {
  at: "2026-11-24T12:00:00+00:00",
  version: "1.0",
  servers: [
    {
      id: "ops_gateway",
      command: ["/venv/python", "mcp_servers/ops_gateway.py"],
      cwd: "/work/faraday",
      env_names: ["OPS_TOKEN"],
      agents: ["dispatcher", "builder"],
      read_only: ["health", "brief"],
      enabled: true,
      status: "configured",
      tools_cached: 2,
    },
  ],
};

const tools = {
  tools: [
    { name: "ops_health", remote: "health", read_only: true, description: "Read health.", input_schema: {} },
    { name: "ops_notify", remote: "notify", read_only: false, description: "Send a note.", input_schema: {} },
  ],
};

test("agent subroutes keep the existing section and legacy MCP alias", () => {
  assert.equal(parseHash("#/agents/mcp").sub, "mcp");
  assert.equal(parseHash("#/mcp").name, "agents");
  assert.equal(parseHash("#/mcp").sub, "mcp");
});

test("MCP lists configured servers and never exposes environment values", () => {
  const html = renderMcp({ mcp });
  assert.match(html, /ops_gateway/);
  assert.match(html, /configured/);
  assert.match(html, /OPS_TOKEN|Environment values are passed by name/);
  assert.doesNotMatch(html, /secret-value/);
  assert.match(html, /Health/);
  assert.match(html, /Inspect/);
});

test("MCP detail separates read-only calls from gated tools", () => {
  const html = renderMcp({
    mcp,
    selected: "ops_gateway",
    health: { server: "ops_gateway", healthy: true, status: "ok", detail: "", latency_ms: 12 },
    tools,
    tool: "ops_health",
    call: { tool: "ops_health", success: true, result: { ok: true, text: "healthy", structured: null } },
  });
  assert.match(html, /id="fw-mcp-call-form"/);
  assert.match(html, /ops_health/);
  assert.match(html, /gated/);
  assert.match(html, /healthy/);
  assert.match(html, /only tools listed as read-only/);
  assert.doesNotMatch(html, /secret-value/);
});

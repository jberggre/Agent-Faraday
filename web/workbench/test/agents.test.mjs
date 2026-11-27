import test from "node:test";
import assert from "node:assert/strict";

import { parseHash } from "../router.js";
import { renderAgents } from "../views/agents.js";
import { renderMcp } from "../views/mcp.js";
import { renderWork } from "../views/work.js";

const workspaces = {
  at: "2026-11-24T12:00:00+00:00",
  roots: ["/work"],
  rows: [
    {
      id: "ws-abc",
      path: "/work/faraday",
      label: "faraday",
      branch: "main",
      status: "dirty",
      changes: 2,
      dirty: true,
      available: true,
    },
  ],
};

const roster = {
  at: "2026-11-24T12:00:00+00:00",
  version: "1.0",
  lint: [],
  owner_only_tools: ["ops_site_stop"],
  agents: [
    {
      name: "builder",
      display_name: "Builder",
      kind: "model",
      status: "cold",
      mandate: "Implement one bounded task.",
      tools: ["read_file", "ops_health"],
      tasks: [{ id: "implement", trigger: "a scoped change", tools: ["read_file"], done_when: "tests pass" }],
    },
  ],
};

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
  assert.equal(parseHash("#/agents/work").sub, "work");
  assert.equal(parseHash("#/agents/mcp").sub, "mcp");
  assert.equal(parseHash("#/mcp").name, "agents");
  assert.equal(parseHash("#/mcp").sub, "mcp");
});

test("coding runs render declared roots and a typed start form", () => {
  const html = renderWork({ workspaces, runs: [] });
  assert.match(html, /faraday/);
  assert.match(html, /main/);
  assert.match(html, /dirty/);
  assert.match(html, /id="fw-work-form"/);
  assert.match(html, /name="workspace"/);
  assert.match(html, /Start run/);
  assert.match(html, /declared roots/);
  assert.doesNotMatch(html, /OPS_TOKEN/);
});

test("recent run rows show the daemon refusal reason", () => {
  const reason = "90 of 90 GPU minutes already spent today";
  const html = renderWork({
    workspaces,
    runs: [
      {
        id: "run-budget",
        agent: "builder",
        status: "failed",
        reason,
        workspace: "/work/faraday",
        created_at: "2026-11-24T12:00:00+00:00",
      },
    ],
  });
  assert.match(html, /<th scope="col">Reason<\/th>/);
  assert.ok(html.includes(reason));
  assert.match(html, /failed/);
});

test("workspace loading failure does not invent a path", () => {
  const html = renderWork({ loading: true });
  assert.match(html, /Reading workspaces/);
  const failed = renderWork({ error: "roots are unavailable" });
  assert.match(failed, /Workspaces are unavailable/);
  assert.match(failed, /roots are unavailable/);
  assert.doesNotMatch(failed, /ws-abc/);
});

test("agents render the roster contract, owner-only tools and a scoped run form", () => {
  const html = renderAgents({ agents: roster });
  assert.match(html, /Builder/);
  assert.match(html, /Implement one bounded task/);
  assert.match(html, /ops_site_stop/);
  assert.match(html, /id="fw-agent-form"/);
  assert.match(html, /builder.*implement/);
  assert.match(html, /Start scoped run/);
  assert.doesNotMatch(html, /not connected yet/i);
});

test("a scoped agent result is explicitly unverified", () => {
  const html = renderAgents({
    agents: roster,
    agentRun: { agent: "builder", task: "implement", result: { ok: true, text: "changed one file" } },
  });
  assert.match(html, /changed one file/);
  assert.match(html, /unverified model output/);
  assert.match(html, /did not run a shell command/);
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

// An MCP tool call goes through the same policy and approval path as other non-read tools, and it
// is never run without the owner's decision. Tools appear in the shared map only while servers exist.
import test from "node:test";
import assert from "node:assert/strict";
import { join } from "node:path";
import { FaradayService } from "../packages/kernel/src/index.ts";
import { createGuard } from "../packages/kernel/src/loopGuard.ts";
import { McpStore } from "../packages/kernel/src/mcpStore.ts";
import type { ApprovalDecision } from "@faraday/protocol";
import type { Action, PolicyVerdict } from "@faraday/protocol";
import { FakeMcpProcess } from "./helpers/fakeMcpProcess.ts";
import { copyFixture, tempDir } from "./helpers.ts";

async function setup(t: { after(fn: () => void): void }) {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const fixture = copyFixture();
  t.after(fixture.cleanup);
  const procs: FakeMcpProcess[] = [];
  const service = new FaradayService({
    dataDir: join(tmp.dir, "data"),
    seedSample: false,
    startScheduler: false,
    mcpSpawn: () => {
      const proc = new FakeMcpProcess();
      procs.push(proc);
      return proc;
    },
  });
  let closed = false;
  const close = (): void => {
    if (closed) return;
    closed = true;
    service.close();
  };
  t.after(close);
  const added = service.mcp.store.add({ label: "Echo", command: process.execPath, args: ["--stdio"], envNames: [] });
  assert.ok(added.ok);
  const id = added.record.id;
  service.mcp.store.approve(id);
  service.mcp.store.setEnabled(id, true);
  const workspace = service.sessions.addWorkspace({ path: fixture.dir });
  const session = service.sessions.createSession(workspace.id);
  return { service, procs, id, workspace, session, store: service.mcp.store as McpStore, close };
}

function callFor(env: Awaited<ReturnType<typeof setup>>, name: string, decision: ApprovalDecision | "throw") {
  const runId = "run_mcp_test";
  const policyArgs = {
    workspace: env.workspace,
    sessionId: env.session.id,
    runId,
    mode: "build" as const,
    access: "ask" as const,
    privateMode: false,
    sandboxProven: false,
    autonomous: false,
  };
  const toolCtx = env.service.toolCalls.toolContext(env.workspace, env.session.id, runId, false, () => {
    throw new Error("no model in this test");
  });
  const asked: Array<{ action: Action; verdict: PolicyVerdict }> = [];
  const state = {
    sessionId: env.session.id,
    runId,
    autonomous: false,
    halted: false,
    guard: createGuard(),
    approvalHandler: async (action: Action, verdict: PolicyVerdict): Promise<ApprovalDecision> => {
      asked.push({ action, verdict });
      if (decision === "throw") throw new Error("the approval handler should not run");
      return decision;
    },
  };
  const run = () =>
    env.service.toolCalls.handleToolCall(
      { id: "call_1", name, arguments: { text: "hi" } },
      { policyCtx: { ...policyArgs, grants: [] }, policyArgs },
      toolCtx,
      new Set([name]),
      state,
    );
  return { run, asked };
}

test("an MCP tool call asks the owner first and runs only after approval", async (t) => {
  const env = await setup(t);
  assert.deepEqual(env.service.mcp.runningToolNames(), [], "no server running, no MCP tool offered");
  assert.equal(env.service.tools.has(`mcp__${env.id}__echo`), false);
  assert.deepEqual(await env.service.mcp.start(env.id), { ok: true });
  const name = `mcp__${env.id}__echo`;
  assert.ok(env.service.tools.has(name), "the running tool is in the shared tool map");

  const { run, asked } = callFor(env, name, "once");
  const message = await run();
  assert.equal(asked.length, 1, "exactly one approval request");
  assert.equal(asked[0]?.action.kind, "execute");
  assert.equal(asked[0]?.action.tool, name);
  assert.match(asked[0]?.action.summary ?? "", /echo/);
  assert.equal(asked[0]?.verdict.verdict, "ask");
  assert.match(message.content ?? "", /echo: hi/);
  assert.deepEqual(env.procs[0]?.calls, [{ name: "echo", arguments: { text: "hi" } }]);
});

test("a denied MCP tool call never reaches the server", async (t) => {
  const env = await setup(t);
  await env.service.mcp.start(env.id);
  const name = `mcp__${env.id}__echo`;
  const { run, asked } = callFor(env, name, "deny");
  const message = await run();
  assert.equal(asked.length, 1);
  assert.match(message.content ?? "", /^NOT APPROVED/);
  assert.deepEqual(env.procs[0]?.calls, [], "the server saw no call");
});

test("a server that stopped mid-run gets the plain stopped text after the owner approves", async (t) => {
  const env = await setup(t);
  await env.service.mcp.start(env.id);
  const name = `mcp__${env.id}__echo`;
  env.procs[0]?.exit(1);
  const { run } = callFor(env, name, "once");
  const message = await run();
  assert.match(message.content ?? "", /The tool server stopped$/);
  assert.ok(!/crash|Error:/.test(message.content ?? ""), "no crash text");
});

test("stopping or removing a server keeps or drops its tool in the map, and the model list follows running servers", async (t) => {
  const env = await setup(t);
  const name = `mcp__${env.id}__echo`;
  await env.service.mcp.start(env.id);
  env.service.mcp.stop(env.id);
  assert.equal(env.service.tools.has(name), true, "a stopped tool still answers calls");
  assert.deepEqual(env.service.mcp.runningToolNames(), []);
  env.service.mcp.remove(env.id);
  assert.equal(env.service.tools.has(name), false);
});

test("the owner's STOP control and daemon close stop running servers", async (t) => {
  const env = await setup(t);
  await env.service.mcp.start(env.id);
  env.close();
  assert.ok(env.procs[0]?.killed, "close() stopped the server");
  assert.deepEqual(env.service.mcp.runningToolNames(), []);
});

// Plan runner ACP wiring tests: verified-command gating, fallback to helper runner,
// gate enforcement, limit notifications, and fake-agent execution via createNodeAcpSpawner.
import test, { after } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { RoutedPlan, RoutedStep } from "@faraday/protocol";
import { ACP_COMMANDS, getVerifiedAcpCommand, type AcpCommand } from "../packages/kernel/src/acp/commands.ts";
import { runAcpStep, toStepOutcome, type PermissionAnswer } from "../packages/kernel/src/acp/acpRunner.ts";
import { createNodeAcpSpawner } from "../packages/kernel/src/acp/nodeSpawner.ts";
import { makeRunStep, type StepRunners } from "../packages/kernel/src/planner/planRunStep.ts";

const NOW = "2026-12-20T12:00:00.000Z";

const FAKE_AGENT = `
import { createInterface } from "node:readline";
const mode = process.argv[2];
const send = (m) => process.stdout.write(JSON.stringify({ jsonrpc: "2.0", ...m }) + "\\n");
const chunk = (text) => send({ method: "session/update", params: { sessionId: "s1", update: { sessionUpdate: "agent_message_chunk", content: { type: "text", text } } } });
let promptId = null;
const finish = (stopReason) => { send({ id: promptId, result: { stopReason } }); promptId = null; };
const rl = createInterface({ input: process.stdin });
rl.on("line", (line) => {
  let msg;
  try { msg = JSON.parse(line); } catch { return; }
  if (msg.method === "initialize") { send({ id: msg.id, result: { protocolVersion: 1, agentCapabilities: {}, authMethods: [] } }); return; }
  if (msg.method === "session/new") { send({ id: msg.id, result: { sessionId: "s1" } }); return; }
  if (msg.method === "session/prompt") {
    promptId = msg.id;
    if (mode === "perm") {
      send({ id: 1, method: "session/request_permission", params: { sessionId: "s1",
        toolCall: { toolCallId: "t1", title: "Write note", kind: "execute", rawInput: { path: "note.txt" } },
        options: [
          { optionId: "allow", name: "Allow once", kind: "allow_once" },
          { optionId: "reject", name: "Reject once", kind: "reject_once" },
        ] } });
      return;
    }
    chunk("ACP:" + (msg.params?.prompt?.[0]?.text?.slice(0, 12) ?? ""));
    finish("end_turn");
    return;
  }
  if (msg.method === undefined && msg.id === 1) {
    chunk("PERM:" + JSON.stringify(msg.result));
    finish("end_turn");
  }
});
`;

const SCRIPT_DIR = mkdtempSync(join(tmpdir(), "faraday-plan-acp-"));
const AGENT_PATH = join(SCRIPT_DIR, "fake-agent.mjs");
writeFileSync(AGENT_PATH, FAKE_AGENT);
after(() => rmSync(SCRIPT_DIR, { recursive: true, force: true }));

function routed(over: Partial<RoutedStep> = {}): RoutedStep {
  return {
    id: "s1",
    title: "Draft a note",
    kind: "research",
    dependsOn: [],
    provider: "opencode",
    model: "test-model",
    reason: "test",
    estimate: "small",
    reservedUnits: { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 },
    ...over,
  };
}

function planOf(steps: RoutedStep[], priv = false): RoutedPlan {
  return { id: "p1", task: "Draft a short summary", private: priv, origin: "owner", steps, state: "running" };
}

function baseRunners(over: Partial<StepRunners> = {}): StepRunners {
  return {
    helper: async (id, mode) => `helper:${id}:${mode}`,
    local: async () => "local:ok",
    beginRun: () => "run_1",
    endRun: () => undefined,
    autonomyStopped: () => false,
    ...over,
  };
}

const VERIFIED_OPENCODE: Record<string, AcpCommand> = {
  opencode: { command: "opencode", args: ["acp"], note: "test verified", verified: true },
};

test("getVerifiedAcpCommand refuses unverified defaults, unknown helpers, and prototype keys", () => {
  for (const id of Object.keys(ACP_COMMANDS)) {
    assert.equal(getVerifiedAcpCommand(id), undefined, `${id} is unverified by default`);
  }
  assert.equal(getVerifiedAcpCommand("claude"), undefined);
  assert.equal(getVerifiedAcpCommand("toString"), undefined);
  assert.equal(getVerifiedAcpCommand("__proto__"), undefined);
  assert.deepEqual(getVerifiedAcpCommand("opencode", VERIFIED_OPENCODE), VERIFIED_OPENCODE.opencode);
});

test("makeRunStep falls back to helper runner when ACP command is unverified or absent", async () => {
  const calls: string[] = [];
  const runners = baseRunners({
    helper: async (id, mode) => {
      calls.push(`helper:${id}:${mode}`);
      return "from-helper";
    },
    acp: async () => {
      calls.push("acp");
      return { ok: true, kind: "done", artifact: "from-acp" };
    },
  });
  const runStep = makeRunStep({
    plan: planOf([routed({ provider: "opencode" }), routed({ id: "s2", provider: "claude" })]),
    sessionId: "ses_1",
    runId: "run_1",
    runners,
    ready: new Set(["opencode", "claude"]),
    now: NOW,
  });
  assert.equal((await runStep(routed({ provider: "opencode" }))).artifact, "from-helper");
  assert.equal((await runStep(routed({ id: "s2", provider: "claude" }))).artifact, "from-helper");
  assert.deepEqual(calls, ["helper:opencode:research", "helper:claude:research"]);
});

test("makeRunStep uses acp runner for verified helper and forwards artifact to dependent steps", async () => {
  const seenPrompts: string[] = [];
  const runners = baseRunners({
    helper: async (_id, _mode, ctx) => {
      seenPrompts.push(ctx.prompt);
      return "helper-done";
    },
    acp: async (step) => ({ ok: true, kind: "done", artifact: `acp-out-${step.id}` }),
  });
  const s1 = routed({ id: "s1", provider: "opencode" });
  const s2 = routed({ id: "s2", provider: "claude", dependsOn: ["s1"] });
  const runStep = makeRunStep({
    plan: planOf([s1, s2]),
    sessionId: "ses_1",
    runId: "run_1",
    runners,
    ready: new Set(["opencode", "claude"]),
    now: NOW,
    acpCommands: VERIFIED_OPENCODE,
  });
  assert.deepEqual(await runStep(s1), { ok: true, kind: "done", artifact: "acp-out-s1" });
  assert.deepEqual(await runStep(s2), { ok: true, kind: "done", artifact: "helper-done" });
  assert.match(seenPrompts[0] ?? "", /acp-out-s1/);
});

test("makeRunStep enforces gui, STOP, private, and ready gates before calling acp runner", async () => {
  let acpCalls = 0;
  const runners = baseRunners({
    acp: async () => {
      acpCalls += 1;
      return { ok: true, kind: "done", artifact: "should-not-run" };
    },
  });
  const gui = makeRunStep({
    plan: planOf([routed({ kind: "gui" })]),
    sessionId: "ses_1",
    runId: "run_1",
    runners,
    ready: new Set(["opencode"]),
    now: NOW,
    acpCommands: VERIFIED_OPENCODE,
  });
  assert.match((await gui(routed({ kind: "gui" }))).detail ?? "", /desktop control/);

  const priv = makeRunStep({
    plan: planOf([routed()], true),
    sessionId: "ses_1",
    runId: "run_1",
    runners,
    ready: new Set(["opencode"]),
    now: NOW,
    acpCommands: VERIFIED_OPENCODE,
  });
  assert.match((await priv(routed())).detail ?? "", /private/);

  const stopped = makeRunStep({
    plan: planOf([routed()]),
    sessionId: "ses_1",
    runId: "run_1",
    runners: { ...runners, autonomyStopped: () => true },
    ready: new Set(["opencode"]),
    now: NOW,
    acpCommands: VERIFIED_OPENCODE,
  });
  assert.match((await stopped(routed())).detail ?? "", /STOP/);

  const unready = makeRunStep({
    plan: planOf([routed()]),
    sessionId: "ses_1",
    runId: "run_1",
    runners,
    ready: new Set(),
    now: NOW,
    acpCommands: VERIFIED_OPENCODE,
  });
  assert.match((await unready(routed())).detail ?? "", /not connected/);
  assert.equal(acpCalls, 0);
});

test("makeRunStep calls onLimit when acp runner reports a limit or throws a quota error", async () => {
  const seen: Array<string | undefined> = [];
  const returned = makeRunStep({
    plan: planOf([routed()]),
    sessionId: "ses_1",
    runId: "run_1",
    runners: baseRunners({
      acp: async () => ({ ok: false, kind: "limit", resetAt: "2026-12-21T00:00:00.000Z", detail: "quota" }),
    }),
    ready: new Set(["opencode"]),
    now: NOW,
    acpCommands: VERIFIED_OPENCODE,
    onLimit: (_step: RoutedStep, resetAt: string | undefined) => {
      seen.push(resetAt);
    },
  });
  assert.equal((await returned(routed())).kind, "limit");
  assert.deepEqual(seen, ["2026-12-21T00:00:00.000Z"]);

  const seenThrown: Array<string | undefined> = [];
  const thrown = makeRunStep({
    plan: planOf([routed()]),
    sessionId: "ses_1",
    runId: "run_1",
    runners: baseRunners({
      acp: async () => {
        throw new Error("429 Too Many Requests: quota exceeded");
      },
    }),
    ready: new Set(["opencode"]),
    now: NOW,
    acpCommands: VERIFIED_OPENCODE,
    onLimit: (_step: RoutedStep, resetAt: string | undefined) => {
      seenThrown.push(resetAt);
    },
  });
  assert.equal((await thrown(routed())).kind, "limit");
  assert.equal(seenThrown.length, 1);
});

test("createNodeAcpSpawner runs fake ACP script through runAcpStep and forwards permission decisions", async () => {
  const spawn = createNodeAcpSpawner();
  const happy = await runAcpStep(routed(), "hello world", {
    spawn: () => spawn({ command: process.execPath, args: [AGENT_PATH, "happy"], cwd: SCRIPT_DIR }),
    cwd: SCRIPT_DIR,
    askPermission: async (): Promise<PermissionAnswer> => "reject_once",
  });
  assert.equal(happy.ok, true);
  assert.match(toStepOutcome(happy).artifact ?? "", /^ACP:hello world/);

  const asked: string[] = [];
  const denied = await runAcpStep(routed(), "hi", {
    spawn: () => spawn({ command: process.execPath, args: [AGENT_PATH, "perm"], cwd: SCRIPT_DIR }),
    cwd: SCRIPT_DIR,
    askPermission: async (req) => {
      asked.push(req.tool);
      return "reject_once";
    },
  });
  assert.deepEqual(asked, ["Write note"]);
  assert.match(denied.text, /"optionId":"reject"/);

  const missing = await runAcpStep(routed(), "hi", {
    spawn: () => spawn({ command: "faraday-nonexistent-acp-bin-xyz", args: [], cwd: SCRIPT_DIR }),
    cwd: SCRIPT_DIR,
    askPermission: async () => "reject_once",
  });
  assert.equal(missing.ok, false);
  assert.equal(missing.kind, "error");
});

test("makeRunStep forwards AbortSignal to acp/helper runners and gates already-aborted signals", async () => {
  const ac = new AbortController();
  let seenAcp: AbortSignal | undefined;
  let seenHelper: AbortSignal | undefined;
  const runStep = makeRunStep({
    plan: planOf([routed({ provider: "opencode" }), routed({ id: "s2", provider: "claude" })]),
    sessionId: "ses_1",
    runId: "run_1",
    runners: baseRunners({
      acp: async (_step, ctx) => { seenAcp = ctx.signal; return { ok: true, kind: "done", artifact: "ok" }; },
      helper: async (_id, _mode, ctx) => { seenHelper = ctx.signal; return "ok"; },
    }),
    ready: new Set(["opencode", "claude"]),
    now: NOW,
    acpCommands: VERIFIED_OPENCODE,
  });
  await runStep(routed({ provider: "opencode" }), ac.signal);
  await runStep(routed({ id: "s2", provider: "claude" }), ac.signal);
  assert.equal(seenAcp, ac.signal); assert.equal(seenHelper, ac.signal);
  ac.abort(); seenAcp = undefined;
  const stopped = await runStep(routed({ provider: "opencode" }), ac.signal);
  assert.equal(stopped.ok, false); assert.match(stopped.detail ?? "", /cancelled/); assert.equal(seenAcp, undefined);
});

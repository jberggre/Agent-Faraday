import test, { after } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { RoutedStep } from "@faraday/protocol";
import { ACP_COMMANDS } from "../packages/kernel/src/acp/commands.ts";
import {
  runAcpStep,
  type AcpDeps,
  type AcpProcess,
  type AcpSpawnSpec,
  type AcpSpawner,
  type PermissionAnswer,
} from "../packages/kernel/src/acp/acpRunner.ts";

// A fake ACP agent, written to a temp folder and run with node. No real CLI is ever started.
const FAKE_AGENT = `
import { createInterface } from "node:readline";
const mode = process.argv[2];
const send = (m) => process.stdout.write(JSON.stringify({ jsonrpc: "2.0", ...m }) + "\\n");
const chunk = (text) => send({ method: "session/update", params: { sessionId: "s1", update: { sessionUpdate: "agent_message_chunk", content: { type: "text", text } } } });
let promptId = null;
let capsSeen = null;
const finishPrompt = (stopReason) => { send({ id: promptId, result: { stopReason } }); promptId = null; };
const rl = createInterface({ input: process.stdin });
rl.on("line", (line) => {
  if (mode === "silent") return;
  let msg;
  try { msg = JSON.parse(line); } catch { return; }
  if (mode === "garbage" && msg.method === "initialize") { process.stdout.write("this is not json\\n"); return; }
  if (msg.method === "initialize") {
    capsSeen = msg.params.clientCapabilities;
    send({ id: msg.id, result: { protocolVersion: 1, agentCapabilities: {}, authMethods: [] } });
    return;
  }
  if (msg.method === "session/new") {
    if (mode === "auth") { send({ id: msg.id, error: { code: -32000, message: "Authentication required" } }); return; }
    if (mode === "ratelimit") { send({ id: msg.id, error: { code: -32001, message: "HTTP 429 rate limit exceeded token=SECRET-ABC" } }); return; }
    if (mode === "crash") { process.stderr.write("token=SECRET-XYZ\\n"); process.exit(3); }
    send({ id: msg.id, result: { sessionId: "s1" } });
    return;
  }
  if (msg.method === "session/prompt") {
    promptId = msg.id;
    if (mode === "happy") { chunk("Hel"); chunk("lo"); finishPrompt("end_turn"); }
    if (mode === "caps") { chunk(JSON.stringify(capsSeen)); finishPrompt("end_turn"); }
    if (mode === "perm") {
      send({ id: 900, method: "session/request_permission", params: { sessionId: "s1",
        toolCall: { toolCallId: "t1", title: "Run ls", kind: "execute", rawInput: { command: "ls" } },
        options: [
          { optionId: "always", name: "Always", kind: "allow_always" },
          { optionId: "allow", name: "Allow once", kind: "allow_once" },
          { optionId: "reject", name: "Reject once", kind: "reject_once" },
        ] } });
    }
    if (mode === "cancel") chunk("working");
    if (mode === "unknown") send({ id: 77, method: "terminal/create", params: { sessionId: "s1" } });
    return;
  }
  if (msg.method === "session/cancel") {
    if (mode === "cancel") { chunk("CANCEL_SEEN"); finishPrompt("cancelled"); }
    return;
  }
  if (msg.method === undefined && msg.id === 900 && mode === "perm") {
    chunk("PERM:" + JSON.stringify(msg.result)); finishPrompt("end_turn"); return;
  }
  if (msg.method === undefined && msg.id === 77 && mode === "unknown") {
    chunk("REPLY:" + msg.error.code); finishPrompt("end_turn");
  }
});
`;

const SCRIPT_DIR = mkdtempSync(join(tmpdir(), "faraday-acp-test-"));
const AGENT_PATH = join(SCRIPT_DIR, "fake-agent.mjs");
writeFileSync(AGENT_PATH, FAKE_AGENT);
after(() => rmSync(SCRIPT_DIR, { recursive: true, force: true }));

const FAST = { initMs: 1500, sessionMs: 1500, promptMs: 5000, cancelGraceMs: 500 };

function nodeSpawner(mode: string, seen: AcpSpawnSpec[] = []): AcpSpawner {
  return (spec) => {
    seen.push(spec);
    const child = spawn(process.execPath, [AGENT_PATH, mode], {
      stdio: ["pipe", "pipe", "pipe"],
      env: { PATH: process.env.PATH ?? "" },
    });
    child.stdin.on("error", () => {});
    const proc: AcpProcess = {
      send: (data) => child.stdin.write(data),
      onStdout: (cb) => child.stdout.on("data", cb),
      onStderr: (cb) => child.stderr.on("data", cb),
      onExit: (cb) => child.on("exit", (code) => cb(code)),
      kill: () => child.kill(),
    };
    return proc;
  };
}

function step(provider = "opencode"): RoutedStep {
  return {
    id: "s1",
    title: "Draft a note",
    kind: "research",
    dependsOn: [],
    provider,
    model: "test-model",
    reason: "test",
    estimate: "small",
    reservedUnits: { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 },
  };
}

function deps(mode: string, extra: Partial<AcpDeps> = {}): AcpDeps {
  return {
    spawn: nodeSpawner(mode),
    askPermission: async (): Promise<PermissionAnswer> => "reject_once",
    cwd: SCRIPT_DIR,
    limits: FAST,
    ...extra,
  };
}

test("prompt streams chunks and finishes done, using the table command for the helper", async () => {
  const seen: AcpSpawnSpec[] = [];
  const out = await runAcpStep(step(), "hi", deps("happy", { spawn: nodeSpawner("happy", seen) }));
  assert.equal(out.ok, true);
  assert.equal(out.kind, "done");
  assert.equal(out.text, "Hello");
  assert.equal(seen[0]?.command, "opencode");
  assert.deepEqual(seen[0]?.args, ["acp"]);
});

test("client advertises no file-system or terminal capability", async () => {
  const out = await runAcpStep(step(), "hi", deps("caps"));
  assert.deepEqual(JSON.parse(out.text), { fs: { readTextFile: false, writeTextFile: false }, terminal: false });
});

test("permission request calls askPermission and a reject is returned to the agent", async () => {
  const asked: Array<{ tool: string; detail: string }> = [];
  const out = await runAcpStep(
    step(),
    "hi",
    deps("perm", {
      askPermission: async (req) => {
        asked.push(req);
        return "reject_once";
      },
    }),
  );
  assert.equal(asked.length, 1, "askPermission is called once, even though the agent offered allow_always");
  assert.match(asked[0]?.tool ?? "", /Run ls/);
  assert.match(out.text, /"optionId":"reject"/);
  assert.doesNotMatch(out.text, /"optionId":"allow"/);
});

test("an approve is returned only when askPermission says allow_once", async () => {
  const out = await runAcpStep(step(), "hi", deps("perm", { askPermission: async () => "allow_once" }));
  assert.match(out.text, /"optionId":"allow"\}/);
  assert.doesNotMatch(out.text, /always/);
});

test("a thrown askPermission answer is a reject", async () => {
  const out = await runAcpStep(
    step(),
    "hi",
    deps("perm", {
      askPermission: async () => {
        throw new Error("card dismissed");
      },
    }),
  );
  assert.match(out.text, /"optionId":"reject"/);
});

test("an unknown askPermission answer is a reject", async () => {
  const out = await runAcpStep(
    step(),
    "hi",
    deps("perm", { askPermission: async () => "allow_always" as unknown as PermissionAnswer }),
  );
  assert.match(out.text, /"optionId":"reject"/);
  assert.doesNotMatch(out.text, /"optionId":"allow"/);
});

test("cancel is sent to the agent when the step is stopped", async () => {
  const controller = new AbortController();
  setTimeout(() => controller.abort(), 200);
  const out = await runAcpStep(step(), "hi", deps("cancel", { signal: controller.signal }));
  assert.equal(out.ok, false);
  assert.equal(out.kind, "error");
  assert.equal(out.reason, "stopped");
  assert.match(out.text, /CANCEL_SEEN/);
});

test("an agent that never answers initialize times out as error", async () => {
  const out = await runAcpStep(step(), "hi", deps("silent", { limits: { ...FAST, initMs: 300 } }));
  assert.equal(out.ok, false);
  assert.equal(out.kind, "error");
  assert.equal(out.reason, "timeout");
});

test("auth-needed maps to a needs sign-in outcome", async () => {
  const out = await runAcpStep(step(), "hi", deps("auth"));
  assert.equal(out.ok, false);
  assert.equal(out.reason, "needs-sign-in");
});

test("JSON-RPC agent-error surfaces scrubbed error message in text for limit classification", async () => {
  const out = await runAcpStep(step(), "hi", deps("ratelimit"));
  assert.equal(out.ok, false);
  assert.equal(out.reason, "agent-error");
  assert.match(out.text, /429 rate limit/);
  assert.doesNotMatch(out.text, /SECRET-ABC/);
});

test("a crash is an error and its stderr text never reaches the outcome", async () => {
  const out = await runAcpStep(step(), "hi", deps("crash"));
  assert.equal(out.ok, false);
  assert.equal(out.kind, "error");
  assert.equal(out.reason, "crashed");
  assert.doesNotMatch(JSON.stringify(out), /SECRET-XYZ/);
});

test("an unknown method from the agent gets a JSON-RPC error reply and does not hang", async () => {
  const out = await runAcpStep(step(), "hi", deps("unknown"));
  assert.equal(out.ok, true);
  assert.equal(out.text, "REPLY:-32601");
});

test("a line that is not JSON-RPC from the agent is a protocol error", async () => {
  const out = await runAcpStep(step(), "hi", deps("garbage"));
  assert.equal(out.ok, false);
  assert.equal(out.reason, "protocol");
});

test("a helper with no ACP command is an error and nothing is spawned", async () => {
  let spawned = false;
  const out = await runAcpStep(
    step("claude"),
    "hi",
    deps("happy", {
      spawn: () => {
        spawned = true;
        throw new Error("should not spawn");
      },
    }),
  );
  assert.equal(out.ok, false);
  assert.equal(out.reason, "no-command");
  assert.equal(spawned, false);
});

test("ACP_COMMANDS holds only the six documented helpers, each unverified, and no claude or codex entry", () => {
  assert.deepEqual(Object.keys(ACP_COMMANDS).sort(), ["agy", "copilot", "gemini", "hermes", "opencode", "qwen"]);
  assert.deepEqual(ACP_COMMANDS.gemini?.args, ["--acp"]);
  assert.deepEqual(ACP_COMMANDS.copilot?.args, ["--acp", "--stdio"]);
  for (const entry of Object.values(ACP_COMMANDS)) {
    assert.equal(entry.verified, false);
    assert.ok(entry.note.length > 0);
  }
});

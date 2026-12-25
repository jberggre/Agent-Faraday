// Golden trace: a safety net for the run loop in packages/kernel/src/runLoop.ts.
//
// Each scenario drives a real FaradayService through the scripted fake Ollama server (the same gateway
// as tests/run-loop.test.ts) and records the ordered service events (type and data) plus the final run status.
// The recording is normalised (ids and times replaced by stable labels, temp paths by names) and compared in two parts:
//   - tests/fixtures/golden-events.json: the ordered events (type and data) and the final status. Strict, never regenerated casually.
//     UPDATE_GOLDEN=1 rewrites it.
//   - tests/fixtures/golden-prompts.json: for each context note, the prefix hash and the token counts that the system
//     prompt sets (estimatedTokens and segments.system; tool descriptions are part of the system prompt). Compared with its
//     own diff. UPDATE_GOLDEN_PROMPTS=1 rewrites it.
// Those three fields are removed from the events before they are compared, so a prompt change shows up in the prompts file.
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { createFakeServer } from "./helpers/fakeServer.ts";
import { asksForNotes, notesOn } from "./helpers/scriptedRun.ts";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import assert from "node:assert/strict";
import type { FaradayService } from "../packages/kernel/src/index.ts";
import { copyFixture, makeService } from "./helpers.ts";

const FIXTURE_DIR = join(dirname(fileURLToPath(import.meta.url)), "fixtures");
const EVENTS_PATH = join(FIXTURE_DIR, "golden-events.json");
const PROMPTS_PATH = join(FIXTURE_DIR, "golden-prompts.json");
const UPDATE = process.env.UPDATE_GOLDEN === "1";
const UPDATE_PROMPTS = process.env.UPDATE_GOLDEN_PROMPTS === "1";

// ---------------------------------------------------------------------------
// Scripted fake model gateway. Copied from tests/run-loop.test.ts, where these helpers are not exported.

type ScriptedChunk = Record<string, unknown>;

function textReply(text: string): ScriptedChunk[] {
  return [
    { message: { content: text }, done: false },
    { done: true, done_reason: "stop", prompt_eval_count: 1, eval_count: 1 },
  ];
}

function toolReply(calls: Array<{ name: string; arguments: Record<string, unknown> }>, doneReason = "stop"): ScriptedChunk[] {
  return [
    { message: { content: "", tool_calls: calls.map((call) => ({ function: call })) }, done: false },
    { done: true, done_reason: doneReason, prompt_eval_count: 1, eval_count: 1 },
  ];
}

// Each /api/chat request gets the next scripted reply; the last reply repeats.
function startScriptedOllama(replies: ScriptedChunk[][], delayMs: (requestIndex: number) => number = () => 0): Promise<{
  url: string;
  requests: Array<{ messages: Array<{ role: string; content?: string }> }>;
  close: () => Promise<void>;
}> {
  const requests: Array<{ messages: Array<{ role: string; content?: string }>; model?: string }> = [];
  const server = createFakeServer(async (req, res) => {
    if (req.method === "GET" && req.url === "/api/tags") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ models: [{ name: "fake:latest", size: 1_000_000, capabilities: ["tools"], details: { parameter_size: "1B" } }] }));
      return;
    }
    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
    const body = JSON.parse(Buffer.concat(chunks).toString("utf8")) as { messages: Array<{ role: string; content?: string }>; stream?: boolean };
    requests.push(body);
    // A request for notes is answered here, so that the replies of a test need not foresee one.
    const script = asksForNotes(body) ? textReply(notesOn(body)) : replies[Math.min(requests.filter((sent) => !asksForNotes(sent)).length - 1, replies.length - 1)];
    const wait = delayMs(requests.length - 1);
    setTimeout(() => {
      if (res.writableEnded) return;
      if (body.stream === false) {
        // Non-streaming callers (the subagent) get one JSON object with the whole reply.
        const last = script[script.length - 1] as { done_reason?: string };
        const parts = script.map((chunk) => (chunk.message ?? {}) as { content?: string; tool_calls?: unknown[] });
        const message = {
          content: parts.map((part) => part.content ?? "").join(""),
          tool_calls: parts.flatMap((part) => part.tool_calls ?? []),
        };
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({ message: { role: "assistant", ...message }, done: true, done_reason: last.done_reason ?? "stop", prompt_eval_count: 1, eval_count: 1 }));
        return;
      }
      res.writeHead(200, { "content-type": "application/x-ndjson" });
      res.end(script.map((chunk) => `${JSON.stringify(chunk)}\n`).join(""));
    }, wait);
  });
  return new Promise((resolvePromise) => {
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : 0;
      resolvePromise({
        url: `http://127.0.0.1:${port}`,
        requests,
        close: () => {
          server.closeAllConnections?.();
          return new Promise<void>((done) => server.close(() => done()));
        },
      });
    });
  });
}

type ScriptedFake = Awaited<ReturnType<typeof startScriptedOllama>>;

async function scriptedEnv(t: { after: (fn: () => unknown) => void }, replies: ScriptedChunk[][], localContextWindow = 4096, delayMs?: (requestIndex: number) => number) {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  delete process.env.FARADAY_FORCE_DEMO;
  const fake = await startScriptedOllama(replies, delayMs);
  const fixture = copyFixture();
  const env = await makeService();
  t.after(async () => {
    env.cleanup();
    fixture.cleanup();
    await fake.close();
    if (previousDemo !== undefined) process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  await env.service.connections.setLocalModel({ localModel: "fake:latest", ollamaUrl: fake.url, localContextWindow, localTimeoutMs: 30_000 });
  // A fixed name: the default is the random temp folder name, and the context prefix hash includes it.
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir, name: "golden-calc" });
  const session = env.service.sessions.createSession(workspace.id);
  return { fake, env, session, workspace };
}

// ---------------------------------------------------------------------------
// Recording and normalisation

interface TraceEvent {
  type: string;
  data: Record<string, unknown>;
}

interface Recorded {
  status: string;
  error: string | null;
  events: TraceEvent[];
}

interface RunSpec {
  replies: ScriptedChunk[][];
  prompt: string;
  mode: "ask" | "build";
  approve?: () => Promise<"once" | "deny">;
  delayMs?: (requestIndex: number) => number;
  maxSteps?: number;
  /** Route for the turn. Defaults to the loopback route, so the scripted Ollama server answers. */
  route?: "private" | "deep";
  localContextWindow?: number;
  /** Runs before the turn starts, after the workspace exists. */
  prepare?: (service: FaradayService, workspacePath: string) => Promise<void>;
  act?: (service: FaradayService, fake: ScriptedFake, runId: string) => Promise<void>;
}

// Keys whose values change between runs (wall-clock time or durations).
const DROP_KEYS = new Set(["durationMs", "ttftMs", "expiresAt", "createdAt", "startedAt", "finishedAt", "at", "updatedAt"]);
// Shapes of generated ids: newId() ("prefix_" + 16 hex), the Ollama tool-call id ("ollama_call_<index>_<Date.now()>") and the demo call id.
const ID_SHAPES = [/^[a-z]+_[0-9a-f]{16}$/, /^[a-z]+(?:_[a-z]+)*_\d+_\d{13}$/, /^demo_call_[a-z0-9]+$/];

interface Normaliser {
  ids: Map<string, string>;
  paths: Array<[string, string]>;
}

function normaliseValue(value: unknown, n: Normaliser): unknown {
  if (typeof value === "string") {
    // Durations printed inside tool output ("exit 0 · 55 ms") change every run.
    let out = value.replace(/\b\d+ ms\b/g, "<ms>");
    for (const [from, to] of n.paths) out = out.split(from).join(to);
    if (out !== value) return out;
    if (ID_SHAPES.some((shape) => shape.test(value))) {
      let label = n.ids.get(value);
      if (!label) {
        label = `<id-${n.ids.size + 1}>`;
        n.ids.set(value, label);
      }
      return label;
    }
    return value;
  }
  if (typeof value === "number") return value >= 1_000_000_000 ? "<time>" : value;
  if (Array.isArray(value)) return value.map((item) => normaliseValue(item, n));
  if (value && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [key, inner] of Object.entries(value)) {
      if (DROP_KEYS.has(key)) continue;
      out[key] = normaliseValue(inner, n);
    }
    return out;
  }
  return value;
}

// The model requests are kept for assertions; checkAgainstFixture reads only status, error and events.
type RecordedRun = Recorded & { modelRequests: ScriptedFake["requests"] };

async function recordRun(t: { after: (fn: () => unknown) => void }, spec: RunSpec): Promise<RecordedRun> {
  const { fake, env, session, workspace } = await scriptedEnv(t, spec.replies, spec.localContextWindow ?? 4096, spec.delayMs);
  env.service.updateHarness({ maxSteps: spec.maxSteps ?? 10 });
  if (spec.prepare) await spec.prepare(env.service, workspace.path);
  const handle = env.service.runControl.startTurn(
    session.id,
    { text: spec.prompt, mode: spec.mode, access: "ask", route: spec.route ?? "private" },
    spec.approve ? { approve: spec.approve } : {},
  );
  if (spec.act) await spec.act(env.service, fake, handle.runId);
  await env.service.runControl.waitForRun(handle.runId);
  const run = env.service.store.getRun(handle.runId);
  const n: Normaliser = {
    ids: new Map(),
    paths: [
      [workspace.path, "<workspace>"],
      [env.dataDir, "<data>"],
      [dirname(env.dataDir), "<tmp>"],
    ],
  };
  const events: TraceEvent[] = env.service.store
    .listEvents(session.id)
    .filter((event) => event.runId === handle.runId)
    // How much the model reads depends on the prompt size. tests/run-pace.test.ts checks the numbers.
    .map((event) => (event.type === "note" && event.data.kind === "model" ? { type: event.type, data: { kind: "model", tokens: "N" } } : { type: event.type, data: normaliseValue(event.data, n) as Record<string, unknown> }));
  const error = run?.error ? (normaliseValue(run.error, n) as string) : null;
  return { status: run?.status ?? "missing", error, events, modelRequests: fake.requests };
}

// The trim count depends on the prompt size, so the events record N in its place. The exact counts are pinned in
// tests/context-trim-counts.test.ts with a fixed prompt size.
function maskTrimCounts(run: RecordedRun): RecordedRun {
  const events = run.events.map((event) =>
    event.type === "note" && event.data.kind === "trim"
      ? { type: event.type, data: { ...event.data, trimCount: "N", text: "Trimmed N old tool outputs to keep the context small." } }
      : event,
  );
  return { ...run, events };
}

function lineDiff(want: string[], got: string[]): string {
  const n = want.length;
  const m = got.length;
  const lcs: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      lcs[i][j] = want[i] === got[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    }
  }
  const ops: string[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (want[i] === got[j]) {
      ops.push(`  ${want[i]}`);
      i++;
      j++;
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) {
      ops.push(`- ${want[i]}`);
      i++;
    } else {
      ops.push(`+ ${got[j]}`);
      j++;
    }
  }
  while (i < n) ops.push(`- ${want[i++]}`);
  while (j < m) ops.push(`+ ${got[j++]}`);
  // Keep changed lines with two lines of context on each side; collapse the rest.
  const changed = ops.map((op) => !op.startsWith("  "));
  const out: string[] = [];
  let gap = false;
  ops.forEach((op, k) => {
    const near = changed.slice(Math.max(0, k - 2), k + 3).some(Boolean);
    if (near) {
      out.push(op);
      gap = false;
    } else if (!gap) {
      out.push("  ...");
      gap = true;
    }
  });
  return out.join("\n");
}

interface EventsFile {
  format: string;
  scenarios: Record<string, Pick<Recorded, "status" | "error" | "events">>;
}

// What the system prompt sets on a context note: its hash, its estimated size and the size of its system segment.
interface ContextPrompt {
  prefixHash: string;
  estimatedTokens: number;
  systemTokens: number;
}

interface PromptsFile {
  format: string;
  scenarios: Record<string, { contextNotes: ContextPrompt[] }>;
}

function readFixture<T>(path: string, empty: T): T {
  return existsSync(path) ? (JSON.parse(readFileSync(path, "utf8")) as T) : empty;
}

// Moves the prompt-derived fields out of each context note and into its own record, in event order.
// The rest of the note keeps its key order, so the events file stays readable.
function splitRecorded(actual: Recorded): { events: Pick<Recorded, "status" | "error" | "events">; prompts: { contextNotes: ContextPrompt[] } } {
  const contextNotes: ContextPrompt[] = [];
  const events = actual.events.map((event) => {
    const data = event.data;
    if (data.kind !== "context" || typeof data.prefixHash !== "string") return event;
    const segments = { ...(data.segments as Record<string, unknown>) };
    contextNotes.push({ prefixHash: data.prefixHash, estimatedTokens: data.estimatedTokens as number, systemTokens: segments.system as number });
    delete segments.system;
    const kept: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(data)) {
      if (key === "prefixHash" || key === "estimatedTokens") continue;
      kept[key] = key === "segments" ? segments : value;
    }
    return { type: event.type, data: kept };
  });
  return { events: { status: actual.status, error: actual.error, events }, prompts: { contextNotes } };
}

function assertSameJson(message: string, expected: unknown, actual: unknown): void {
  const want = JSON.stringify(expected, null, 2).split("\n");
  const got = JSON.stringify(actual, null, 2).split("\n");
  if (want.join("\n") !== got.join("\n")) assert.fail(`${message} (- fixture, + this run):\n${lineDiff(want, got)}`);
}

function checkAgainstFixture(name: string, actual: Recorded): void {
  const { events, prompts } = splitRecorded(actual);

  // The prompts file is written before the events check, so a prompts-only regeneration still lands.
  const promptsFile = readFixture<PromptsFile>(PROMPTS_PATH, { format: "golden-prompts/1", scenarios: {} });
  if (UPDATE_PROMPTS) {
    promptsFile.scenarios[name] = prompts;
    writeFileSync(PROMPTS_PATH, `${JSON.stringify(promptsFile, null, 2)}\n`);
  }

  const eventsFile = readFixture<EventsFile>(EVENTS_PATH, { format: "golden-events/1", scenarios: {} });
  if (UPDATE) {
    eventsFile.scenarios[name] = events;
    writeFileSync(EVENTS_PATH, `${JSON.stringify(eventsFile, null, 2)}\n`);
  } else {
    const expected = eventsFile.scenarios[name];
    if (!expected) assert.fail(`No golden events for "${name}" in tests/fixtures/golden-events.json. Run UPDATE_GOLDEN=1 node --test tests/golden-trace.test.ts to write it.`);
    assertSameJson(`Golden events "${name}" changed`, expected, events);
  }

  if (!UPDATE_PROMPTS) {
    const expected = promptsFile.scenarios[name];
    if (!expected) assert.fail(`No golden prompt record for "${name}" in tests/fixtures/golden-prompts.json. Run UPDATE_GOLDEN_PROMPTS=1 node --test tests/golden-trace.test.ts to write it.`);
    assertSameJson(`Golden prompt record "${name}" changed; the system prompt or a tool description differs. If intended, run UPDATE_GOLDEN_PROMPTS=1`, expected, prompts);
  }
}

async function waitFor<T>(fn: () => T | undefined, timeoutMs = 5000): Promise<T> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const value = fn();
    if (value !== undefined) return value;
    if (Date.now() > deadline) throw new Error("Timed out waiting for condition.");
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 25));
  }
}

// ---------------------------------------------------------------------------
// The six scenarios

const PATCH = { path: "src/calc.mjs", oldString: "return a - b;", newString: "return a + b;" };

test("golden 1: a tool call that needs approval runs after the owner approves it", async (t) => {
  const run = await recordRun(t, {
    replies: [toolReply([{ name: "fs_patch", arguments: PATCH }]), toolReply([{ name: "run_check", arguments: { command: "node -e 0" } }]), textReply("Done.")],
    prompt: "Fix the calc",
    mode: "build",
    approve: async () => "once",
  });
  checkAgainstFixture("approval-approved", run);
  assert.equal(run.status, "done", run.error ?? "");
  assert.ok(run.events.some((event) => event.type === "approval.decided" && event.data.decision === "once"));
});

test("golden 2: the same tool call, denied by the owner, changes nothing and the run carries on", async (t) => {
  const run = await recordRun(t, {
    replies: [toolReply([{ name: "fs_patch", arguments: PATCH }]), textReply("The change was not made.")],
    prompt: "Fix the calc",
    mode: "build",
    approve: async () => "deny",
  });
  checkAgainstFixture("approval-denied", run);
  assert.equal(run.status, "done", run.error ?? "");
  assert.ok(run.events.some((event) => event.type === "tool.finished" && event.data.code === "not_approved"));
});

test("golden 3: stop during a model call ends the run as cancelled, and the later reply is never used", async (t) => {
  const run = await recordRun(t, {
    replies: [toolReply([{ name: "fs_list", arguments: {} }]), textReply("Never reached.")],
    delayMs: (index) => (index === 1 ? 1500 : 0),
    prompt: "Explain this project.",
    mode: "ask",
    act: async (service, fake, runId) => {
      // Step 1 has finished and step 2 is waiting on the model.
      await waitFor(() => (fake.requests.length >= 2 ? true : undefined));
      service.runControl.cancelRun(runId);
    },
  });
  checkAgainstFixture("cancel-mid-step", run);
  assert.equal(run.status, "cancelled");
  assert.ok(!run.events.some((event) => event.type === "assistant.message"), "no final answer after stop");
});

test("golden 4: a subagent delegation runs read-only and reports back to the main run", async (t) => {
  const run = await recordRun(t, {
    replies: [
      toolReply([{ name: "subagent", arguments: { prompt: "List the project files.", role: "explore" } }]),
      toolReply([{ name: "fs_list", arguments: {} }]),
      textReply("The project has a calc module and a package file."),
      textReply("Subagent report received."),
    ],
    prompt: "Use a subagent to inspect this project.",
    mode: "build",
    approve: async () => "deny",
  });
  checkAgainstFixture("subagent-delegation", run);
  assert.equal(run.status, "done", run.error ?? "");
  assert.ok(run.events.some((event) => event.type === "note" && event.data.kind === "subagent"));
});

test("golden 5: a tool that fails reports the error to the run and the run goes on", async (t) => {
  const run = await recordRun(t, {
    replies: [toolReply([{ name: "fs_read", arguments: { path: "missing.txt" } }]), textReply("The file is missing.")],
    prompt: "Read the notes file.",
    mode: "ask",
  });
  checkAgainstFixture("tool-error", run);
  assert.equal(run.status, "done", run.error ?? "");
  assert.ok(run.events.some((event) => event.type === "tool.finished" && event.data.ok === false));
});

test("golden 6: the same tool call with the same arguments five times in a row trips the repeat guard", async (t) => {
  const run = await recordRun(t, {
    replies: [toolReply([{ name: "fs_list", arguments: {} }])],
    prompt: "Explain this project.",
    mode: "ask",
    maxSteps: 10,
  });
  checkAgainstFixture("repeat-call-guard", run);
  assert.equal(run.status, "failed");
  assert.match(run.error ?? "", /repeating itself/);
});

// ---------------------------------------------------------------------------
// The daemon stopped flag is read live

test("the daemon stopped flag is read live by the scheduler tick and by a loop already running", async (t) => {
  const { fake, env, session, workspace } = await scriptedEnv(
    t,
    [
      textReply("Scheduled."),
      toolReply([{ name: "fs_list", arguments: {} }]),
      toolReply([{ name: "fs_search", arguments: { query: "calc" } }]),
      textReply("Never reached."),
    ],
    4096,
    (index) => (index === 2 ? 1000 : 0),
  );
  env.service.updateHarness({ maxSteps: 10 });
  const now = Math.floor(Date.now() / 1000);
  // The flag is written by close() and read by the scheduler and the run loop; the context setter is the same field.
  const setStopped = (value: boolean): void => {
    (env.service as unknown as { ctx: { stopped: boolean } }).ctx.stopped = value;
  };
  const makeDueJob = (title: string): string => {
    const job = env.service.scheduler.createJob({
      title,
      prompt: "Say that the job ran.",
      workspaceId: workspace.id,
      schedule: { kind: "once", at: now + 3600 },
      mode: "ask",
      route: "private",
    });
    env.service.store.updateJob(job.id, { nextRunAt: now - 1 });
    return job.id;
  };

  // 1. Flag off: a due job starts.
  const jobA = makeDueJob("due while running");
  env.service.scheduler.schedulerTick();
  await waitFor(() => (env.service.store.getJob(jobA)?.lastStatus === "done" ? true : undefined));

  // 2. Flag set while a loop is in flight: the loop halts at its next step, before another model call.
  const handle = env.service.runControl.startTurn(session.id, { text: "Find the calc.", mode: "ask", access: "ask", route: "private" });
  await waitFor(() => (fake.requests.length >= 3 ? true : undefined));
  setStopped(true);
  await env.service.runControl.waitForRun(handle.runId);
  const run = env.service.store.getRun(handle.runId);
  assert.equal(run?.status, "failed");
  assert.match(run?.error ?? "", /daemon is shutting down/);
  assert.equal(fake.requests.length, 3, "no model call after the flag is set");

  // 3. Flag still set: a newly due job is not started by the tick.
  const jobB = makeDueJob("due while stopped");
  env.service.scheduler.schedulerTick();
  assert.equal(env.service.store.getJob(jobB)?.lastStatus, undefined, "the stopped tick starts nothing");
  assert.equal(env.service.store.getJob(jobB)?.nextRunAt, now - 1, "the stopped tick leaves the job due");
  assert.equal(fake.requests.length, 3);
});

// ---------------------------------------------------------------------------
// Scenarios 7 to 11

// A hosted (OpenAI-compatible) gateway for the spend-cap scenario. Each /chat/completions request gets the next reply; the last repeats.
interface HostedReply {
  text?: string;
  calls?: Array<{ name: string; arguments: Record<string, unknown> }>;
  promptTokens: number;
  completionTokens: number;
}

async function startScriptedHosted(replies: HostedReply[]): Promise<{ url: string; requests: number; close: () => Promise<void> }> {
  let requests = 0;
  const server = createFakeServer(async (req, res) => {
    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
    if (req.method !== "POST" || req.url !== "/chat/completions") {
      res.writeHead(404).end();
      return;
    }
    const reply = replies[Math.min(requests, replies.length - 1)];
    requests++;
    const calls = reply.calls ?? [];
    const body = {
      choices: [
        {
          index: 0,
          finish_reason: calls.length > 0 ? "tool_calls" : "stop",
          message: {
            role: "assistant",
            content: reply.text ?? "",
            tool_calls: calls.map((call, index) => ({ id: `call_${requests}_${index}`, type: "function", function: { name: call.name, arguments: JSON.stringify(call.arguments) } })),
          },
        },
      ],
      usage: { prompt_tokens: reply.promptTokens, completion_tokens: reply.completionTokens },
    };
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify(body));
  });
  return new Promise((resolvePromise) => {
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : 0;
      resolvePromise({
        url: `http://127.0.0.1:${port}`,
        get requests() {
          return requests;
        },
        close: () => {
          server.closeAllConnections?.();
          return new Promise<void>((done) => server.close(() => done()));
        },
      });
    });
  });
}

// Five reads of 400 lines each fill an 8192-token window (the same load the run-loop trim-count test uses).
const BIG_FILES = ["big0.txt", "big1.txt", "big2.txt", "big3.txt", "big4.txt"];

test("golden 7: a run whose tool outputs overflow the context trims old outputs and notes it", async (t) => {
  const run = await recordRun(t, {
    replies: [
      ...BIG_FILES.map((path) => toolReply([{ name: "fs_read", arguments: { path } }])),
      textReply("Done."),
    ],
    prompt: "Read the big files.",
    mode: "ask",
    localContextWindow: 8192,
    prepare: async (_service, workspacePath) => {
      for (const name of BIG_FILES) {
        writeFileSync(join(workspacePath, name), Array.from({ length: 400 }, (_, n) => `line ${n} ${"x".repeat(120)}`).join("\n"));
      }
    },
  });
  checkAgainstFixture("context-trim", maskTrimCounts(run));
  assert.equal(run.status, "done", run.error ?? "");
  assert.ok(run.events.some((event) => event.type === "note" && event.data.kind === "trim"), "the trim note is recorded");
  // What the final model call received: the newest read is intact, the goal and the system prompt are kept, and the note with the pinned facts is there.
  const last = run.modelRequests[run.modelRequests.length - 1].messages;
  const toolOutputs = last.filter((message) => message.role === "tool");
  const newest = toolOutputs[toolOutputs.length - 1];
  assert.ok(newest && !String(newest.content).startsWith("[earlier output omitted:"), "the newest tool output survives the trim");
  assert.equal(last[0].role, "system", "the system prompt is first");
  assert.ok(last.some((message) => message.role === "user" && message.content === "Read the big files."), "the goal stays");
  assert.ok(last.some((message) => message.role === "user" && String(message.content).includes("Your notes from earlier in this job")), "the notes are kept");
});

test("golden 8: a run that uses up its step limit ends unfinished, with a report of what it did", async (t) => {
  const run = await recordRun(t, {
    replies: [toolReply([{ name: "fs_list", arguments: {} }])],
    prompt: "Explain this project.",
    mode: "ask",
    maxSteps: 3,
  });
  checkAgainstFixture("step-limit", run);
  assert.equal(run.status, "failed");
  assert.match(run.error ?? "", /^Step limit reached \(3 steps\)/);
  assert.equal(run.events.filter((event) => event.type === "tool.finished").length, 2, "the third step was kept for the report");
  assert.ok(run.events.some((event) => event.type === "assistant.message" && /used all of its 3 steps/.test(String(event.data.text))));
});

test("golden 9: a hosted run stops before its next model call once the per-run spend cap is reached", async (t) => {
  // No daily cap exists in config: the enforced caps are monthlyCapUsd and perRunCapUsd. This uses the per-run cap, which trips inside the run.
  const hosted = await startScriptedHosted([
    // 4000 prompt tokens at $2.50 per million is $0.01, which reaches the $0.01 per-run cap.
    { calls: [{ name: "fs_list", arguments: {} }], promptTokens: 4000, completionTokens: 0 },
    { text: "Never reached.", promptTokens: 1, completionTokens: 1 },
  ]);
  t.after(() => hosted.close());
  const keyName = "GOLDEN_FAKE_HOSTED_KEY";
  const previousKey = process.env[keyName];
  process.env[keyName] = "golden-fake-key";
  t.after(() => {
    if (previousKey === undefined) delete process.env[keyName];
    else process.env[keyName] = previousKey;
  });
  const run = await recordRun(t, {
    replies: [],
    prompt: "Explain this project.",
    mode: "ask",
    route: "deep",
    prepare: async (service) => {
      service.config.updateModels({
        providers: [{ id: "golden-hosted", label: "Golden fake hosted endpoint", kind: "openai", baseUrl: hosted.url, model: "golden-hosted-model", apiKeyEnv: keyName, private: false }],
      });
      service.config.config.spend.perRunCapUsd = 0.01;
    },
  });
  checkAgainstFixture("spend-cap-stop", run);
  assert.equal(run.status, "failed");
  assert.match(run.error ?? "", /Per-run spend cap reached/);
  assert.equal(hosted.requests, 1, "no second hosted call after the cap");
});

test("golden 10: the daemon stop flag set mid-run halts the loop at the next step, after the current step's tools finish", async (t) => {
  const run = await recordRun(t, {
    replies: [toolReply([{ name: "fs_list", arguments: {} }]), toolReply([{ name: "fs_search", arguments: { query: "calc" } }]), textReply("Never reached.")],
    delayMs: (index) => (index === 1 ? 1000 : 0),
    prompt: "Find the calc.",
    mode: "ask",
    act: async (service, fake) => {
      // Step 2's model call is in flight: the flag is set during the step, so step 2 finishes and step 3 never starts.
      await waitFor(() => (fake.requests.length >= 2 ? true : undefined));
      (service as unknown as { ctx: { stopped: boolean } }).ctx.stopped = true;
    },
  });
  checkAgainstFixture("stop-mid-run", run);
  assert.equal(run.status, "failed");
  assert.match(run.error ?? "", /daemon is shutting down/);
  assert.ok(run.events.some((event) => event.type === "tool.finished" && event.data.name === "fs_search"), "the step in flight still ran its tool");
});

test("golden 11: a run waiting on an approval is cancelled, the approval is denied and the patch is never written", async (t) => {
  const run = await recordRun(t, {
    replies: [toolReply([{ name: "fs_patch", arguments: PATCH }]), textReply("Never reached.")],
    prompt: "Fix the calc",
    mode: "build",
    act: async (service, _fake, runId) => {
      // The run is parked on an approval nobody has answered yet.
      await waitFor(() => (service.store.listApprovals("pending", 50).some((approval) => approval.runId === runId) ? true : undefined));
      service.runControl.cancelRun(runId);
    },
  });
  checkAgainstFixture("approval-revoked-mid-run", run);
  assert.equal(run.status, "cancelled");
  assert.ok(run.events.some((event) => event.type === "approval.decided" && event.data.decision === "deny"), "the waiting approval is denied");
  assert.ok(run.events.some((event) => event.type === "tool.finished" && event.data.name === "fs_patch" && event.data.code === "not_approved"), "the patch was not applied");
  assert.ok(!run.events.some((event) => event.type === "assistant.message"), "no final answer after the stop");
});

import test from "node:test";
import assert from "node:assert/strict";
import { createFakeServer } from "./helpers/fakeServer.ts";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { defaultConfig } from "../packages/kernel/src/config.ts";
import { Store } from "../packages/kernel/src/store.ts";
import { mkdirSync, readdirSync, utimesSync } from "node:fs";
import { SetupRunner, SANDBOX_REFUSAL, createServiceExecutor, sweepBenchTempDirs, type TaskExecutor, type TaskOutcome } from "../packages/kernel/src/setup/runner.ts";
import { probeSandbox } from "@faraday/sys";
import { BENCH_TASKS, type BenchTask } from "../packages/kernel/src/setup/tasks.ts";
import { BENCH_BUSY_MESSAGE } from "../packages/kernel/src/setup/controller.ts";
import { makeService, tempDir } from "./helpers.ts";

const GB = 1024 * 1024 * 1024;

interface StubOptions {
  /** Holds the load request for this model until `release` resolves. */
  holdLoadOf?: string;
  release?: Promise<void>;
  loadStatus?: number;
  probeAnswersWithTool?: boolean;
  chatReply?: string;
}

function startStub(options: StubOptions = {}): Promise<{ url: string; generates: Array<Record<string, unknown>>; chats: () => number; close: () => Promise<void> }> {
  const generates: Array<Record<string, unknown>> = [];
  let chats = 0;
  const server = createFakeServer(async (req, res) => {
    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(Buffer.from(chunk));
    const raw = Buffer.concat(chunks).toString("utf8");
    const body = raw ? (JSON.parse(raw) as Record<string, unknown>) : {};
    const json = (status: number, payload: unknown) => {
      res.writeHead(status, { "content-type": "application/json" });
      res.end(JSON.stringify(payload));
    };
    if (req.method === "GET" && req.url === "/api/tags") {
      return json(200, { models: [{ name: "stub:latest", digest: "sha256:stub", size: GB, capabilities: ["completion", "tools"] }] });
    }
    if (req.method === "POST" && req.url === "/api/show") return json(200, { capabilities: ["completion", "tools"] });
    if (req.method === "GET" && req.url === "/api/ps") return json(200, { models: [{ name: "stub:latest", size: GB, size_vram: 0 }] });
    if (req.method === "POST" && req.url === "/api/generate") {
      generates.push(body);
      if (options.holdLoadOf && body.model === options.holdLoadOf && options.release) await options.release;
      if (options.loadStatus && options.loadStatus !== 200) return json(options.loadStatus, { error: "cannot load" });
      return json(200, { done: true });
    }
    if (req.method === "POST" && req.url === "/api/chat") {
      chats += 1;
      if (options.probeAnswersWithTool === false && JSON.stringify(body).includes("lookup_count")) {
        return json(200, { message: { content: "no tool" } });
      }
      if (JSON.stringify(body).includes("lookup_count")) {
        return json(200, { message: { tool_calls: [{ function: { name: "lookup_count", arguments: { value: 7 } } }] } });
      }
      res.writeHead(200, { "content-type": "application/x-ndjson" });
      res.write(`${JSON.stringify({ message: { content: options.chatReply ?? "Done." }, done: false })}\n`);
      res.end(`${JSON.stringify({ done: true, prompt_eval_count: 5, eval_count: 2 })}\n`);
      return;
    }
    json(404, { error: "not found" });
  });
  return new Promise((resolvePromise) => {
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address() as AddressInfo;
      resolvePromise({
        url: `http://127.0.0.1:${port}`,
        generates,
        chats: () => chats,
        close: () => new Promise<void>((done) => { server.closeAllConnections(); server.close(() => done()); }),
      });
    });
  });
}

const proven = async (): Promise<boolean> => true;
const SANDBOX_PROVEN = (await probeSandbox()).proven;

const TWO_TASKS: BenchTask[] = BENCH_TASKS.filter((t) => t.id === "offbyone" || t.id === "addfn");
const MODEL = { name: "stub:latest", digest: "sha256:stub" };

function passingExecutor(calls: string[]): TaskExecutor {
  return async (task): Promise<TaskOutcome> => {
    calls.push(task.id);
    return { passed: true, seconds: 1.5, tokensPerSec: 20, detail: "ok" };
  };
}

async function waitIdle(runner: SetupRunner): Promise<void> {
  await runner.whenIdle();
}

test("quick job runs every task once, saves each result and unloads the model", async () => {
  const stub = await startStub();
  const tmp = tempDir();
  const store = new Store(join(tmp.dir, "faraday.db"));
  try {
    const calls: string[] = [];
    const runner = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: passingExecutor(calls), tasks: TWO_TASKS, sandboxProven: proven });
    const started = runner.start({ models: [MODEL], mode: "quick" });
    assert.equal(started.status, "running");
    assert.equal(started.total, 2);
    await waitIdle(runner);
    assert.deepEqual(calls, ["offbyone", "addfn"]);
    assert.equal(runner.state().status, "done");
    assert.equal(runner.state().completed, 2);
    const rows = store.listModelBench();
    assert.equal(rows.length, 2);
    assert.equal(rows[0]?.digest, "sha256:stub");
    assert.ok(stub.generates.some((g) => g.keep_alive === 0), "model should be unloaded");
    assert.equal(store.getModelFit("sha256:stub")?.fit, "runs");
  } finally {
    store.close();
    await stub.close();
    tmp.cleanup();
  }
});

test("full job runs three runs per task and skips results already saved", async () => {
  const stub = await startStub();
  const tmp = tempDir();
  const store = new Store(join(tmp.dir, "faraday.db"));
  try {
    store.saveModelBench({ digest: "sha256:stub", model: "stub:latest", mode: "full", taskId: "offbyone", category: "bugs", run: 1, passed: true, seconds: 1, detail: "", at: 1 });
    const calls: string[] = [];
    const runner = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: passingExecutor(calls), tasks: TWO_TASKS, sandboxProven: proven });
    assert.equal(runner.start({ models: [MODEL], mode: "full" }).total, 6);
    await waitIdle(runner);
    assert.equal(calls.length, 5);
    assert.equal(runner.state().completed, 6);
    assert.equal(store.listModelBench().filter((r) => r.mode === "full").length, 6);
  } finally {
    store.close();
    await stub.close();
    tmp.cleanup();
  }
});

test("fresh re-runs saved tasks, while the default resumes them", async () => {
  const stub = await startStub();
  const tmp = tempDir();
  const store = new Store(join(tmp.dir, "faraday.db"));
  try {
    const first: string[] = [];
    const runner = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: passingExecutor(first), tasks: TWO_TASKS, sandboxProven: proven });
    runner.start({ models: [MODEL], mode: "quick" });
    await waitIdle(runner);
    assert.equal(first.length, 2);

    const resumed: string[] = [];
    const again = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: passingExecutor(resumed), tasks: TWO_TASKS, sandboxProven: proven });
    again.start({ models: [MODEL], mode: "quick" });
    await waitIdle(again);
    assert.deepEqual(resumed, []);

    const fresh: string[] = [];
    const rerun = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: passingExecutor(fresh), tasks: TWO_TASKS, sandboxProven: proven });
    rerun.start({ models: [MODEL], mode: "quick", fresh: true });
    await waitIdle(rerun);
    assert.deepEqual(fresh, ["offbyone", "addfn"]);
    assert.equal(store.listModelBench().length, 2);
  } finally {
    store.close();
    await stub.close();
    tmp.cleanup();
  }
});

test("a job refuses to start during a chat run or while another job runs", async () => {
  const stub = await startStub();
  const tmp = tempDir();
  const store = new Store(join(tmp.dir, "faraday.db"));
  try {
    let busy = 1;
    const runner = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => busy, executeTask: passingExecutor([]), tasks: TWO_TASKS, sandboxProven: proven });
    assert.throws(() => runner.start({ models: [MODEL], mode: "quick" }), /chat run is in progress/);
    busy = 0;
    const blocking: TaskExecutor = (_task, ctx) => new Promise((resolvePromise) => ctx.signal.addEventListener("abort", () => resolvePromise({ passed: false, seconds: 0, detail: "stopped" }), { once: true }));
    const slow = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: blocking, tasks: TWO_TASKS, sandboxProven: proven });
    slow.start({ models: [MODEL], mode: "quick" });
    assert.throws(() => slow.start({ models: [MODEL], mode: "quick" }), /already running/);
    slow.cancel();
    await waitIdle(slow);
  } finally {
    store.close();
    await stub.close();
    tmp.cleanup();
  }
});

test("cancel stops after the current task, keeps saved results and does not save the cancelled task", async () => {
  const stub = await startStub();
  const tmp = tempDir();
  const store = new Store(join(tmp.dir, "faraday.db"));
  try {
    const executor: TaskExecutor = (task, ctx) => {
      if (task.id === "offbyone") return Promise.resolve({ passed: true, seconds: 1, detail: "ok" });
      return new Promise((resolvePromise) => ctx.signal.addEventListener("abort", () => resolvePromise({ passed: false, seconds: 0, detail: "stopped" }), { once: true }));
    };
    const runner = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: executor, tasks: TWO_TASKS, sandboxProven: proven });
    runner.start({ models: [MODEL], mode: "quick" });
    await new Promise((r) => setTimeout(r, 100));
    runner.cancel();
    await waitIdle(runner);
    assert.equal(runner.state().status, "cancelled");
    const rows = store.listModelBench();
    assert.equal(rows.find((r) => r.taskId === "offbyone")?.status, "ok");
    assert.equal(rows.find((r) => r.taskId === "addfn")?.status, "error", "a cancelled task is kept as an error row, not scored");
    assert.equal(rows.find((r) => r.taskId === "addfn")?.passed, false);
  } finally {
    store.close();
    await stub.close();
    tmp.cleanup();
  }
});

test("a model without tool calls gets no tasks and is marked no_tools", async () => {
  const stub = await startStub({ probeAnswersWithTool: false });
  const tmp = tempDir();
  const store = new Store(join(tmp.dir, "faraday.db"));
  try {
    const calls: string[] = [];
    const runner = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: passingExecutor(calls), tasks: TWO_TASKS, sandboxProven: proven });
    runner.start({ models: [MODEL], mode: "quick" });
    await waitIdle(runner);
    assert.deepEqual(calls, []);
    assert.equal(store.getModelFit("sha256:stub")?.fit, "no_tools");
    assert.deepEqual([runner.state().completed, runner.state().total], [0, 0], "skipped tasks are not counted as done");
    assert.ok(stub.generates.some((g) => g.keep_alive === 0), "a model that failed the probe must still be unloaded");
    assert.equal(runner.state().status, "done");
  } finally {
    store.close();
    await stub.close();
    tmp.cleanup();
  }
});

test("a model Ollama cannot load is marked wont_run and skipped", async () => {
  const stub = await startStub({ loadStatus: 500 });
  const tmp = tempDir();
  const store = new Store(join(tmp.dir, "faraday.db"));
  try {
    const calls: string[] = [];
    const runner = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: passingExecutor(calls), tasks: TWO_TASKS, sandboxProven: proven });
    runner.start({ models: [MODEL], mode: "quick" });
    await waitIdle(runner);
    assert.deepEqual(calls, []);
    assert.equal(store.getModelFit("sha256:stub")?.fit, "wont_run");
    assert.deepEqual([runner.state().completed, runner.state().total], [0, 0]);
  } finally {
    store.close();
    await stub.close();
    tmp.cleanup();
  }
});

test("the sandbox flag reaches each task", async () => {
  const stub = await startStub();
  const tmp = tempDir();
  const store = new Store(join(tmp.dir, "faraday.db"));
  try {
    const flags: boolean[] = [];
    const runner = new SetupRunner({
      store,
      ollamaUrl: stub.url,
      activeChatRuns: () => 0,
      executeTask: async (_task, ctx) => {
        flags.push(ctx.sandboxed);
        return { passed: true, seconds: 0, detail: "" };
      },
      tasks: TWO_TASKS,
      sandboxProven: async () => true,
    });
    runner.start({ models: [MODEL], mode: "quick" });
    await waitIdle(runner);
    assert.deepEqual(flags, [true, true]);
  } finally {
    store.close();
    await stub.close();
    tmp.cleanup();
  }
});

test("the real executor runs a task that starts with no files and reports the check message", { skip: !SANDBOX_PROVEN }, async () => {
  const stub = await startStub({ chatReply: "Nothing to do." });
  const hostConfig = defaultConfig();
  hostConfig.models = { ...hostConfig.models, ollamaUrl: stub.url };
  try {
    const executor = createServiceExecutor(() => ({ models: hostConfig.models, search: hostConfig.search, privacy: hostConfig.privacy }));
    const task = BENCH_TASKS.find((t) => t.id === "create_run")!;
    const outcome = await executor(task, { model: "stub:latest", mode: "quick", timeoutMs: 60_000, signal: new AbortController().signal, sandboxed: true });
    assert.equal(outcome.passed, false);
    assert.match(outcome.detail, /primes\.mjs missing/);
    assert.doesNotMatch(outcome.detail, /ENOENT/);
  } finally {
    await stub.close();
  }
});

test("the real executor runs one task through a throwaway service and grades it", { skip: !SANDBOX_PROVEN }, async () => {
  const stub = await startStub({ chatReply: "I will not edit files." });
  const hostConfig = defaultConfig();
  hostConfig.models = { ...hostConfig.models, ollamaUrl: stub.url };
  try {
    const executor = createServiceExecutor(() => ({ models: hostConfig.models, search: hostConfig.search, privacy: hostConfig.privacy }));
    const task = BENCH_TASKS.find((t) => t.id === "offbyone")!;
    const outcome = await executor(task, { model: "stub:latest", mode: "quick", timeoutMs: 60_000, signal: new AbortController().signal, sandboxed: true });
    assert.equal(outcome.passed, false);
    assert.match(outcome.detail, /sumTo/);
    assert.ok(stub.chats() >= 1, "the agent loop should have called the model");
  } finally {
    await stub.close();
  }
});

test("the real executor refuses to run unsandboxed, before any model call", async () => {
  const stub = await startStub({ chatReply: "unused" });
  const hostConfig = defaultConfig();
  hostConfig.models = { ...hostConfig.models, ollamaUrl: stub.url };
  try {
    const executor = createServiceExecutor(() => ({ models: hostConfig.models, search: hostConfig.search, privacy: hostConfig.privacy }));
    const task = BENCH_TASKS.find((t) => t.id === "offbyone")!;
    await assert.rejects(executor(task, { model: "stub:latest", mode: "quick", timeoutMs: 60_000, signal: new AbortController().signal, sandboxed: false }), (error: Error) => error.message === SANDBOX_REFUSAL);
    assert.equal(stub.chats(), 0);
  } finally {
    await stub.close();
  }
});

test("a job without a proven sandbox fails up front and runs nothing", async () => {
  const stub = await startStub();
  const tmp = tempDir();
  const store = new Store(join(tmp.dir, "faraday.db"));
  try {
    const calls: string[] = [];
    const runner = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: passingExecutor(calls), tasks: TWO_TASKS, sandboxProven: async () => false });
    runner.start({ models: [MODEL], mode: "quick" });
    await waitIdle(runner);
    const state = runner.state();
    assert.equal(state.status, "failed");
    assert.equal(state.message, "The benchmark needs the Faraday sandbox, and it isn't working on this computer. Nothing was run.");
    assert.deepEqual(calls, []);
    assert.equal(stub.generates.length, 0, "no model may be loaded");
    assert.equal(store.listModelBench().length, 0);
  } finally {
    store.close();
    await stub.close();
    tmp.cleanup();
  }
});

test("an infrastructure failure is stored as an error row and a resumed job runs that task again", async () => {
  const stub = await startStub();
  const tmp = tempDir();
  const store = new Store(join(tmp.dir, "faraday.db"));
  try {
    const throwing: TaskExecutor = async (task) => {
      if (task.id === "addfn") throw new Error("executor broke");
      return { passed: true, seconds: 1, detail: "ok" };
    };
    const first = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: throwing, tasks: TWO_TASKS, sandboxProven: proven });
    first.start({ models: [MODEL], mode: "quick" });
    await waitIdle(first);
    assert.equal(first.state().status, "done");
    const failed = store.listModelBench().find((r) => r.taskId === "addfn");
    assert.equal(failed?.status, "error");
    assert.equal(failed?.detail, "executor broke");

    const retry: string[] = [];
    const again = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: passingExecutor(retry), tasks: TWO_TASKS, sandboxProven: proven });
    again.start({ models: [MODEL], mode: "quick" });
    await waitIdle(again);
    assert.deepEqual(retry, ["addfn"]);
    assert.equal(store.listModelBench().find((r) => r.taskId === "addfn")?.status, "ok");
  } finally {
    store.close();
    await stub.close();
    tmp.cleanup();
  }
});

test("a run that used another model is stored as an error row", async () => {
  const stub = await startStub();
  const tmp = tempDir();
  const store = new Store(join(tmp.dir, "faraday.db"));
  try {
    const other: TaskExecutor = async () => ({ passed: false, seconds: 1, detail: "The run used other:latest instead of stub:latest, so it was not scored.", status: "error" });
    const runner = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: other, tasks: TWO_TASKS, sandboxProven: proven });
    runner.start({ models: [MODEL], mode: "quick" });
    await waitIdle(runner);
    assert.deepEqual(store.listModelBench().map((r) => r.status), ["error", "error"]);
  } finally {
    store.close();
    await stub.close();
    tmp.cleanup();
  }
});

test("a chat turn is refused while a benchmark runs, but the benchmark's own service can still start turns", async () => {
  const { service, cleanup } = await makeService();
  try {
    const workspace = service.sessions.addWorkspace({ path: tempDir().dir, name: "Chat" });
    const session = service.sessions.createSession(workspace.id);
    service.setup.benchRunning = () => true;
    assert.throws(() => service.runControl.startTurn(session.id, { text: "hello", mode: "build", access: "auto", route: "private" }), (error: Error) => error.message === BENCH_BUSY_MESSAGE);
    assert.equal(service.store.listRuns(10).length, 0, "a refused turn must not create a run");
    service.setup.benchRunning = () => false;
    const handle = service.runControl.startTurn(session.id, { text: "hello", mode: "build", access: "auto", route: "private" }, { approve: async () => "once" });
    service.runControl.cancelRun(handle.runId);
    await service.runControl.waitForRun(handle.runId);
  } finally {
    cleanup();
  }
});

test("while a model loads, the job shows that model and stays cancellable", async () => {
  let release!: () => void;
  const gate = new Promise<void>((resolvePromise) => { release = resolvePromise; });
  const stub = await startStub({ holdLoadOf: "second:latest", release: gate });
  const tmp = tempDir();
  const store = new Store(join(tmp.dir, "faraday.db"));
  try {
    const runner = new SetupRunner({ store, ollamaUrl: stub.url, activeChatRuns: () => 0, executeTask: passingExecutor([]), tasks: TWO_TASKS, sandboxProven: proven });
    runner.start({ models: [MODEL, { name: "second:latest", digest: "sha256:second" }], mode: "quick" });
    const deadline = Date.now() + 5000;
    while (runner.state().current?.model !== "second:latest" && Date.now() < deadline) await new Promise((r) => setTimeout(r, 10));
    const during = runner.state();
    assert.equal(during.status, "running");
    assert.equal(during.current?.model, "second:latest");
    assert.match(during.current?.title ?? "", /Loading/);
    runner.cancel();
    release();
    await waitIdle(runner);
    assert.equal(runner.state().status, "cancelled");
  } finally {
    store.close();
    await stub.close();
    tmp.cleanup();
  }
});

test("the startup sweep removes old benchmark folders and leaves recent or unrelated ones alone", async () => {
  const tmp = tempDir();
  try {
    const hourAgo = Date.now() - 2 * 60 * 60 * 1000;
    for (const name of ["faraday-setup-bench-old", "faraday-setup-bench-new", "unrelated-old"]) {
      mkdirSync(join(tmp.dir, name));
    }
    utimesSync(join(tmp.dir, "faraday-setup-bench-old"), hourAgo / 1000, hourAgo / 1000);
    utimesSync(join(tmp.dir, "unrelated-old"), hourAgo / 1000, hourAgo / 1000);
    const removed = await sweepBenchTempDirs({ root: tmp.dir });
    assert.equal(removed, 1);
    assert.deepEqual(readdirSync(tmp.dir).sort(), ["faraday-setup-bench-new", "unrelated-old"]);
  } finally {
    tmp.cleanup();
  }
});

import test from "node:test";
import type { TestContext } from "node:test";
import assert from "node:assert/strict";
import { chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createFakeServer } from "./helpers/fakeServer.ts";
import { copyFixture, makeService, tempDir } from "./helpers.ts";
import { usesLocalCard, waitForGpuTurn } from "../packages/kernel/src/gpuTurns.ts";
import type { ModelAdapter } from "../packages/kernel/src/models.ts";

const FAST = { pollMs: 10, quietMs: 40, releaseMs: 300 };

// One server plays ComfyUI and Ollama. `queue` is what ComfyUI reports as running.
async function fakeCard(t: TestContext) {
  const card = { queue: 0, holding: false, loaded: [] as string[], frees: 0, chats: 0, chatsWhileBusy: 0, unloads: 0, onQueue: () => {}, url: "" };
  const server = createFakeServer((req, res) => {
    const json = (data: unknown): void => {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify(data));
    };
    if (req.url === "/queue") {
      card.onQueue();
      return json({ queue_running: Array(card.queue).fill([]), queue_pending: [] });
    }
    if (req.url === "/system_stats") return json({ devices: [{ torch_vram_total: card.holding ? 10e9 : 0 }] });
    if (req.url === "/free") {
      card.frees++;
      card.holding = false;
      return json({});
    }
    if (req.url === "/api/generate") {
      card.unloads++;
      card.loaded = [];
      return json({ done: true });
    }
    if (req.url === "/api/ps") return json({ models: card.loaded.map((name) => ({ name })) });
    if (req.url === "/api/tags") return json({ models: [{ name: "fake:latest", size: 8000 * 1024 * 1024, capabilities: ["tools"], details: {} }] });
    if (req.url === "/api/chat") {
      card.chats++;
      if (card.queue > 0) card.chatsWhileBusy++;
      res.writeHead(200, { "content-type": "application/x-ndjson" });
      res.end(`${JSON.stringify({ message: { content: "Done." }, done: false })}\n${JSON.stringify({ done: true, prompt_eval_count: 1, eval_count: 1 })}\n`);
      return;
    }
    res.writeHead(404);
    res.end();
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", () => done()));
  const address = server.address();
  card.url = `http://127.0.0.1:${typeof address === "object" && address ? address.port : 0}`;
  t.after(() => {
    server.closeAllConnections?.();
    server.close();
  });
  return card;
}

function setup(t: TestContext, config: Record<string, unknown> | null): string {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  if (config) writeFileSync(join(tmp.dir, "gpu-turns.json"), JSON.stringify(config));
  return tmp.dir;
}

// Stands in for nvidia-smi, so the tests never look at the real card.
function fakeSmi(t: TestContext, mib: { free: number; comfy: number; ollama: number }): { nvidiaSmi: string; set: (next: typeof mib) => void } {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const nvidiaSmi = join(tmp.dir, "smi");
  const set = (next: typeof mib): void => {
    writeFileSync(nvidiaSmi, `#!/bin/sh\ncase "$1" in\n*gpu=*) echo ${next.free};;\n*) echo "/x/ComfyUI/.venv/bin/python, ${next.comfy}"; echo "/usr/local/lib/ollama/llama-server, ${next.ollama}";;\nesac\n`);
    chmodSync(nvidiaSmi, 0o755);
  };
  set(mib);
  return { nvidiaSmi, set };
}

const local = (url: string): ModelAdapter => ({ id: "ollama", model: "fake", kind: "local", baseUrl: url }) as unknown as ModelAdapter;

test("switched off in the settings file, or with no ComfyUI, nothing waits", async (t) => {
  const card = await fakeCard(t);
  card.queue = 1;
  card.holding = true;
  const none = setup(t, null);
  writeFileSync(join(none, "pictures.json"), JSON.stringify({ url: "http://127.0.0.1:9" }));
  assert.equal(await waitForGpuTurn({ configDir: none, adapter: local(card.url), timings: FAST }), 0);
  assert.equal(await waitForGpuTurn({ configDir: setup(t, { enabled: false, comfyUrl: card.url }), adapter: local(card.url), timings: FAST }), 0);
  assert.equal(card.frees, 0);
});

test("a hosted model never waits; llama.cpp on this computer does", async () => {
  const adapter = (baseUrl: string): ModelAdapter => ({ id: "x", model: "m", kind: "hosted", baseUrl }) as unknown as ModelAdapter;
  assert.equal(usesLocalCard(adapter("https://api.openai.com/v1")), false);
  assert.equal(usesLocalCard(adapter("http://localhost.example.com/v1")), false);
  assert.equal(usesLocalCard(adapter("http://127.0.0.1:8080/v1")), true);
});

test("waits for a render, says so once, then goes on", async (t) => {
  const card = await fakeCard(t);
  card.queue = 1;
  let polls = 0;
  card.onQueue = () => {
    if (++polls === 5) card.queue = 0;
  };
  const notes: string[] = [];
  const waited = await waitForGpuTurn({ configDir: setup(t, { enabled: true, nvidiaSmi: "/nonexistent", comfyUrl: card.url }), adapter: local(card.url), timings: FAST, onWait: (text) => notes.push(text) });
  assert.ok(waited >= 30, `waited ${waited} ms`);
  assert.equal(notes.length, 1);
});

test("idle ComfyUI is asked to release before a model loads, but not when the model is loaded already", async (t) => {
  const card = await fakeCard(t);
  const configDir = setup(t, { enabled: true, nvidiaSmi: "/nonexistent", comfyUrl: card.url });
  card.holding = true;
  card.loaded = ["fake:latest"];
  await waitForGpuTurn({ configDir, adapter: local(card.url), timings: FAST });
  assert.equal(card.frees, 0);
  card.loaded = [];
  await waitForGpuTurn({ configDir, adapter: local(card.url), timings: FAST });
  assert.equal(card.frees, 1);
});

test("a short gap between two images in a batch does not count as finished", async (t) => {
  const card = await fakeCard(t);
  card.holding = true;
  let polls = 0;
  card.onQueue = () => {
    polls++;
    card.queue = polls === 1 || (polls >= 3 && polls < 8) ? (polls === 1 ? 0 : 1) : 0;
    if (polls < 8) assert.equal(card.frees, 0);
  };
  await waitForGpuTurn({ configDir: setup(t, { enabled: true, nvidiaSmi: "/nonexistent", comfyUrl: card.url }), adapter: local(card.url), timings: FAST });
  assert.equal(card.frees, 1);
  assert.ok(polls >= 8);
});

test("a live lock file counts as a render, a dead one does not", async (t) => {
  const card = await fakeCard(t);
  const configDir = setup(t, null);
  const lock = join(configDir, "worker.lock");
  writeFileSync(join(configDir, "gpu-turns.json"), JSON.stringify({ enabled: true, nvidiaSmi: "/nonexistent", comfyUrl: card.url, lockFiles: [lock] }));
  writeFileSync(lock, JSON.stringify({ pid: 2 ** 30 }));
  assert.ok((await waitForGpuTurn({ configDir, adapter: local(card.url), timings: FAST })) < 500);
  writeFileSync(lock, JSON.stringify({ pid: process.pid }));
  const stop = new AbortController();
  setTimeout(() => stop.abort(), 60);
  await assert.rejects(waitForGpuTurn({ configDir, adapter: local(card.url), timings: FAST, signal: stop.signal }), /cancelled/i);
});

test("ComfyUI being off does not hold Faraday up", async (t) => {
  const configDir = setup(t, { enabled: true, nvidiaSmi: "/nonexistent", comfyUrl: "http://127.0.0.1:9" });
  assert.ok((await waitForGpuTurn({ configDir, adapter: local("http://127.0.0.1:9"), timings: FAST })) < 1000);
});

test("a real run waits for the render, shows the note, and the wait is not charged to its time limit", async (t) => {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  delete process.env.FARADAY_FORCE_DEMO;
  const card = await fakeCard(t);
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    if (previousDemo !== undefined) process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  await env.service.connections.setLocalModel({ localModel: "fake:latest", ollamaUrl: card.url, localContextWindow: 8192, localTimeoutMs: 30_000 });
  mkdirSync(env.service.config.configDir, { recursive: true });
  writeFileSync(join(env.service.config.configDir, "gpu-turns.json"), JSON.stringify({ enabled: true, nvidiaSmi: "/nonexistent", comfyUrl: card.url }));
  env.service.updateHarness({ turnTimeoutMs: 5000 });
  card.queue = 1;
  setTimeout(() => (card.queue = 0), 6500);
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  const handle = env.service.runControl.startTurn(session.id, { text: "Say done.", mode: "ask", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(card.chatsWhileBusy, 0);
  assert.equal(card.chats, 1);
  const notes = env.service.store.listEvents(session.id).filter((event) => event.type === "note" && event.data.reason === "gpu-turn");
  assert.equal(notes.length, 1);

  // Stop works while Faraday is waiting.
  card.queue = 1;
  const second = env.service.runControl.startTurn(session.id, { text: "Say done again.", mode: "ask", access: "ask", route: "private" });
  setTimeout(() => env.service.runControl.cancelRun(second.runId), 1500);
  const stopped = await env.service.runControl.waitForRun(second.runId);
  assert.notEqual(stopped.status, "done");
  assert.equal(card.chats, 1);
});

test("the driver's number decides when ComfyUI has let go, even when ComfyUI reports nothing", async (t) => {
  const card = await fakeCard(t);
  const smi = fakeSmi(t, { free: 4000, comfy: 10234, ollama: 0 });
  const configDir = setup(t, { enabled: true, comfyUrl: card.url, nvidiaSmi: smi.nvidiaSmi });
  let released = 0;
  const watch = setInterval(() => {
    if (card.frees === 0 || released) return;
    released = 1;
    setTimeout(() => {
      smi.set({ free: 14500, comfy: 282, ollama: 0 });
      released = Date.now();
    }, 150);
  }, 5);
  t.after(() => clearInterval(watch));
  await waitForGpuTurn({ configDir, adapter: local(card.url), timings: { ...FAST, releaseMs: 5000 } });
  assert.equal(card.frees, 1);
  assert.ok(released > 1, "went on before the card was free");
});

test("a model stuck on the processor is reloaded once, a healthy or too large one is left alone", async (t) => {
  const card = await fakeCard(t);
  const smi = fakeSmi(t, { free: 3600, comfy: 282, ollama: 10868 });
  const configDir = setup(t, { enabled: true, comfyUrl: card.url, nvidiaSmi: smi.nvidiaSmi });
  const go = async (): Promise<void> => {
    card.loaded = ["fake:latest"];
    await waitForGpuTurn({ configDir, adapter: local(card.url), timings: FAST });
  };
  await go();
  assert.equal(card.unloads, 0, "healthy");
  smi.set({ free: 2500, comfy: 282, ollama: 3000 });
  await go();
  assert.equal(card.unloads, 0, "no room to gain");
  smi.set({ free: 11000, comfy: 282, ollama: 3000 });
  await go();
  assert.equal(card.unloads, 1, "stuck");
  await go();
  assert.equal(card.unloads, 1, "not again straight away");
});

test("with no settings file, a model waits while a local ComfyUI is rendering, with a plain note", async (t) => {
  const card = await fakeCard(t);
  card.queue = 1;
  const configDir = setup(t, null);
  writeFileSync(join(configDir, "pictures.json"), JSON.stringify({ url: card.url }));
  const said: string[] = [];
  setTimeout(() => (card.queue = 0), 60);
  const waited = await waitForGpuTurn({ configDir, adapter: local(card.url), timings: FAST, onWait: (text) => said.push(text) });
  assert.ok(waited >= 40, `waited ${waited}`);
  assert.deepEqual(said.length, 1);
  assert.match(said[0]!, /Waiting for a render/);
});

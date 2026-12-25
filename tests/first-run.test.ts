// A new owner's first minutes: a model to choose, no reply from the Demo model unless asked, documents left alone.

import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, rmSync } from "node:fs";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { isNoModelError } from "../apps/web/src/sendError.ts";
import { sandboxFix } from "../apps/sys/src/index.ts";
import { NO_MODEL_MESSAGE } from "../packages/kernel/src/models.ts";
import { startersFor } from "../packages/kernel/src/setup/starters.ts";
import type { SetupState } from "../packages/protocol/src/index.ts";
import { tempDir } from "./helpers.ts";
import { createFakeServer } from "./helpers/fakeServer.ts";

/** An Ollama whose downloads add a model to its list. */
async function fakeOllama(names: string[]) {
  const pulled: string[] = [];
  const server = createFakeServer((req, res) => {
    let raw = "";
    req.on("data", (chunk) => (raw += chunk));
    req.on("end", () => {
      const json = (body: unknown) => { res.writeHead(200, { "content-type": "application/json" }); res.end(JSON.stringify(body)); };
      if (req.url === "/api/tags") return json({ models: names.map((name) => ({ name, digest: `sha256:${name}`, size: 1e9 })) });
      if (req.url === "/api/show") return json({ capabilities: ["completion", "tools"] });
      if (req.url === "/api/pull") {
        const { model } = JSON.parse(raw) as { model: string };
        pulled.push(model);
        names.push(model);
        res.writeHead(200);
        return res.end('{"status":"pulling","total":1048576,"completed":1048576}\n{"status":"success"}\n');
      }
      return json({ models: [] });
    });
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", () => done()));
  return { url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, pulled, close: () => new Promise<void>((done) => { server.closeAllConnections(); server.close(() => done()); }) };
}

async function newInstall(names: string[], dir = tempDir()) {
  const forced = process.env.FARADAY_FORCE_DEMO;
  delete process.env.FARADAY_FORCE_DEMO;
  const ollama = await fakeOllama(names);
  const running = await createFaradayServer({ dataDir: join(dir.dir, "data"), port: 0, seedSample: true, startScheduler: false, token: "t", webDist: join(dir.dir, "web") });
  running.service.config.updateModels({ ...running.service.config.config.models, ollamaUrl: ollama.url });
  const call = async (method: string, path: string, body?: unknown) => {
    const res = await fetch(`http://127.0.0.1:${running.port}/api${path}`, { method, headers: { authorization: "Bearer t", "content-type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
    return { status: res.status, body: (await res.json()) as Record<string, any> };
  };
  return { call, ollama, service: running.service, dir, close: async () => { await running.close(); await ollama.close(); if (forced !== undefined) process.env.FARADAY_FORCE_DEMO = forced; } };
}

test("with another model than the set one, a message is refused with a reason and leaves no run, until the owner picks", async () => {
  const app = await newInstall(["other:7b"]);
  try {
    const workspaceId = app.service.store.listWorkspaces()[0]?.id;
    const { id } = (await app.call("POST", "/sessions", { workspaceId })).body;
    const refused = await app.call("POST", `/sessions/${id}/messages`, { text: "Hello" });
    assert.equal(refused.status, 409);
    assert.equal(refused.body.error, NO_MODEL_MESSAGE);
    assert.ok(isNoModelError(refused.body.error));
    assert.equal(app.service.store.listRuns(10).length, 0);

    const before = (await app.call("GET", "/setup")).body as SetupState;
    assert.deepEqual(before.mainModel, { name: "gemma4:12b", installed: false });
    assert.equal((await app.call("PUT", "/models/local", { localModel: "other:7b" })).status, 200);
    assert.deepEqual(((await app.call("GET", "/setup")).body as SetupState).mainModel, { name: "other:7b", installed: true });

    // Private messages are checked the same way, and the owner can still ask for the Demo model.
    app.service.config.updateModels({ ...app.service.config.config.models, localModel: "gone:1b" });
    app.service.gateway.invalidateLocalProbe();
    assert.equal((await app.call("POST", `/sessions/${id}/messages`, { text: "Hello", route: "private" })).status, 409);
    const demo = await app.call("POST", `/sessions/${id}/messages`, { text: "Hello", allowDemo: true });
    assert.equal(demo.status, 202);
    assert.equal((await app.service.runControl.waitForRun(demo.body.runId)).status, "done");
  } finally {
    await app.close();
    app.dir.cleanup();
  }
});

test("a scheduled or command line turn without a model fails with the reason, not with a Demo reply", async () => {
  const app = await newInstall([]);
  try {
    const session = app.service.sessions.createSession(app.service.store.listWorkspaces()[0]!.id);
    const { runId } = app.service.runControl.startTurn(session.id, { text: "Hello" }, { autonomous: true });
    const result = await app.service.runControl.waitForRun(runId);
    assert.equal(result.status, "failed");
    assert.equal(result.error, NO_MODEL_MESSAGE);
  } finally {
    await app.close();
    app.dir.cleanup();
  }
});

async function pullDone(app: Awaited<ReturnType<typeof newInstall>>): Promise<string> {
  for (let i = 0; i < 100; i++) {
    const { pull } = (await app.call("GET", "/setup")).body as SetupState;
    if (pull.status !== "running") { assert.equal(pull.status, "done"); return pull.message ?? ""; }
    await new Promise((done) => setTimeout(done, 20));
  }
  throw new Error("The download did not end.");
}

test("a suggested model is downloaded and used, only from the list, and never replaces a working main model", async () => {
  const app = await newInstall([]);
  try {
    assert.equal((await app.call("POST", "/setup/pull", { starter: "evil/thing:latest" })).status, 400);
    assert.equal((await app.call("POST", "/setup/pull", { starter: "qwen3.5:4b" })).status, 200);
    assert.match(await pullDone(app), /now answers with qwen3\.5:4b/);
    assert.equal(app.service.config.config.models.localModel, "qwen3.5:4b");
    await app.call("POST", "/setup/pull", { starter: "gemma4:12b" });
    assert.match(await pullDone(app), /still answers with qwen3\.5:4b/);
    assert.equal(app.service.config.config.models.localModel, "qwen3.5:4b");
    assert.deepEqual(app.ollama.pulled, ["qwen3.5:4b", "gemma4:12b"]);
  } finally {
    await app.close();
    app.dir.cleanup();
  }
});

test("the first suggestion follows the graphics card", () => {
  const first = (vramMb: number, ramMb: number) => startersFor({ gpu: vramMb ? { name: "x", vendor: "nvidia", vramMb } : null, ramMb }).find((s) => s.recommended)?.name;
  assert.equal(first(16_376, 32_000), "gemma4:12b");
  assert.equal(first(12_282, 32_000), "gemma4:12b");
  assert.equal(first(8_188, 16_000), "qwen3.5:4b");
  assert.equal(first(0, 16_000), "qwen3.5:4b");
  assert.equal(first(0, 8_000), undefined);
});

test("documents start switched off in a new install, and an older install keeps its choice", async () => {
  const dir = tempDir();
  const documentsOn = async (app: Awaited<ReturnType<typeof newInstall>>) => (await app.call("GET", "/suggestions")).body.sources.find((s: { id: string }) => s.id === "documents").on;
  const fresh = await newInstall([], dir);
  try {
    assert.equal(await documentsOn(fresh), false);
    // An install from before this change has the database and no saved choice.
    assert.equal((await fresh.call("POST", "/suggestions/sources", { id: "documents", on: true })).status, 200);
  } finally {
    await fresh.close();
  }
  assert.ok(existsSync(join(dir.dir, "data", "suggestions.db")));
  const again = await newInstall([], dir);
  try {
    assert.equal(await documentsOn(again), true);
  } finally {
    await again.close();
  }
  const { SuggestionStore } = await import("../packages/kernel/src/suggestions/suggestionStore.ts");
  const path = join(dir.dir, "data", "suggestions.db");
  rmSync(path, { force: true }); rmSync(`${path}-wal`, { force: true }); rmSync(`${path}-shm`, { force: true });
  new SuggestionStore(path).close();
  const older = await newInstall([], dir);
  try {
    assert.equal(await documentsOn(older), true);
  } finally {
    await older.close();
    dir.cleanup();
  }
});

test("the sandbox advice names what to run", () => {
  assert.match(sandboxFix({ backend: "bwrap-missing", proven: false }) ?? "", /apt install bubblewrap/);
  assert.match(sandboxFix({ backend: "bubblewrap", proven: false }) ?? "", /scripts\/fix-sandbox\.sh/);
  assert.equal(sandboxFix({ backend: "bubblewrap", proven: true }), null);
});

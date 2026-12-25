// /api/setup contract over HTTP: auth, shapes, validation and dismissal. No real Ollama or Hugging Face is used.

import test from "node:test";
import assert from "node:assert/strict";
import { createFakeServer } from "./helpers/fakeServer.ts";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import type { FaradayServer } from "../apps/daemon/src/server.ts";
import type { SetupState } from "../packages/protocol/src/index.ts";
import { tempDir } from "./helpers.ts";

function startOllama(): Promise<{ url: string; close: () => Promise<void> }> {
  const server = createFakeServer((req, res) => {
    const json = (status: number, body: unknown) => {
      res.writeHead(status, { "content-type": "application/json" });
      res.end(JSON.stringify(body));
    };
    if (req.url === "/api/tags") return json(200, { models: [{ name: "tiny:latest", digest: "sha256:tiny", size: 500 * 1024 * 1024, capabilities: ["completion", "tools"] }] });
    if (req.url === "/api/show") return json(200, { capabilities: ["completion", "tools"] });
    if (req.url === "/api/ps") return json(200, { models: [] });
    json(404, { error: "nope" });
  });
  return new Promise((resolvePromise) => {
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address() as AddressInfo;
      resolvePromise({ url: `http://127.0.0.1:${port}`, close: () => new Promise<void>((done) => { server.closeAllConnections(); server.close(() => done()); }) });
    });
  });
}

test("setup routes: auth, state shape, validation, dismissal", async () => {
  const tmp = tempDir();
  const ollama = await startOllama();
  const running: FaradayServer = await createFaradayServer({
    dataDir: join(tmp.dir, "data"),
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: "setup-token-123",
    webDist: join(tmp.dir, "web"),
  });
  const base = `http://127.0.0.1:${running.port}/api/setup`;
  const auth = { authorization: "Bearer setup-token-123", "content-type": "application/json" };
  try {
    running.service.config.updateModels({ ...running.service.config.config.models, ollamaUrl: ollama.url });

    const unauthorized = await fetch(base);
    assert.equal(unauthorized.status, 401);

    const state = (await (await fetch(base, { headers: auth })).json()) as SetupState;
    assert.equal(state.models.length, 1);
    assert.equal(state.models[0]?.fit, "should_run");
    assert.equal(state.models[0]?.measured, false);
    assert.equal(state.job.status, "idle");
    assert.equal(state.pull.status, "idle");
    assert.equal(state.firstRun, true);
    assert.equal(state.dismissed, false);
    assert.ok(state.machine.ramMb > 0);

    const badMode = await fetch(`${base}/bench`, { method: "POST", headers: auth, body: JSON.stringify({ models: ["tiny:latest"], mode: "fast" }) });
    assert.equal(badMode.status, 400);
    const unknown = await fetch(`${base}/bench`, { method: "POST", headers: auth, body: JSON.stringify({ models: ["ghost:latest"], mode: "quick" }) });
    assert.equal(unknown.status, 400);
    assert.match(((await unknown.json()) as { error: string }).error, /not installed/);

    const badPull = await fetch(`${base}/pull`, { method: "POST", headers: auth, body: JSON.stringify({ repo: "../evil", quant: "Q4_K_M" }) });
    assert.equal(badPull.status, 400);

    const cancel = await fetch(`${base}/bench/cancel`, { method: "POST", headers: auth, body: "{}" });
    assert.equal(((await cancel.json()) as { status: string }).status, "idle");

    const dismissed = await fetch(`${base}/dismiss`, { method: "POST", headers: auth, body: "{}" });
    assert.deepEqual(await dismissed.json(), { dismissed: true });
    const after = (await (await fetch(base, { headers: auth })).json()) as SetupState;
    assert.equal(after.firstRun, false);
    assert.equal(after.dismissed, true);
  } finally {
    await running.close();
    await ollama.close();
    tmp.cleanup();
  }
});

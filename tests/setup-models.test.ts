import test from "node:test";
import assert from "node:assert/strict";
import { createFakeServer } from "./helpers/fakeServer.ts";
import type { AddressInfo } from "node:net";
import { bestFitFirst, classifyModel, estimateFit, listInstalledModels, measureLoaded, probeToolCall, readLoaded } from "../packages/kernel/src/setup/models.ts";
import { tempDir } from "./helpers.ts";

const GB = 1024 * 1024 * 1024;

function startStub(toolCallValue: unknown = 7): Promise<{ url: string; close: () => Promise<void> }> {
  const tags = {
    models: [
      { name: "chat:latest", digest: "sha256:chat", size: 2 * GB, capabilities: [] },
      { name: "embed:latest", digest: "sha256:embed", size: GB / 2, capabilities: [] },
      { name: "notools:latest", digest: "sha256:nt", size: GB, capabilities: [] },
    ],
  };
  const server = createFakeServer(async (req, res) => {
    const json = (status: number, body: unknown) => {
      res.writeHead(status, { "content-type": "application/json" });
      res.end(JSON.stringify(body));
    };
    if (req.method === "GET" && req.url === "/api/tags") return json(200, tags);
    if (req.method === "GET" && req.url === "/api/ps") return json(200, { models: [{ name: "chat:latest", size: 2 * GB, size_vram: 2 * GB }] });
    if (req.method === "POST" && req.url === "/api/show") {
      const chunks: Buffer[] = [];
      for await (const chunk of req) chunks.push(Buffer.from(chunk));
      const { model } = JSON.parse(Buffer.concat(chunks).toString("utf8")) as { model: string };
      const capabilities = model.startsWith("embed") ? ["embedding"] : model.startsWith("notools") ? ["completion"] : ["completion", "tools"];
      return json(200, { capabilities });
    }
    if (req.method === "POST" && req.url === "/api/chat") {
      const chunks: Buffer[] = [];
      for await (const chunk of req) chunks.push(Buffer.from(chunk));
      const body = JSON.parse(Buffer.concat(chunks).toString("utf8")) as { model: string };
      if (body.model.startsWith("notools")) return json(200, { message: { content: "I cannot call tools." } });
      return json(200, { message: { tool_calls: [{ function: { name: "lookup_count", arguments: { value: toolCallValue } } }] } });
    }
    json(404, { error: "not found" });
  });
  return new Promise((resolvePromise) => {
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address() as AddressInfo;
      resolvePromise({
        url: `http://127.0.0.1:${port}`,
        close: () => new Promise<void>((done) => server.close(() => done())),
      });
    });
  });
}

test("listInstalledModels drops embedding-only models and reads digests and show capabilities", async () => {
  const stub = await startStub();
  try {
    const models = await listInstalledModels(stub.url);
    assert.deepEqual(models.map((m) => m.name), ["chat:latest", "notools:latest"]);
    assert.equal(models[0]?.digest, "sha256:chat");
    assert.deepEqual(models[0]?.capabilities, ["completion", "tools"]);
    assert.equal(models[0]?.sizeMb, 2048);
  } finally {
    await stub.close();
  }
});

test("estimateFit uses VRAM plus RAM minus headroom and says it is an estimate", () => {
  const machine = { gpu: { name: "GPU", vendor: "nvidia" as const, vramMb: 8192 }, ramMb: 16384 };
  assert.equal(estimateFit(5000, machine).fit, "should_run");
  assert.match(estimateFit(5000, machine).detail, /Not tested yet/);
  assert.equal(estimateFit(20000, machine).fit, "wont_fit");
  assert.equal(estimateFit(8000, machine).fit, "slow", "leaves no room on the card for the conversation");
  assert.match(estimateFit(8000, machine).detail, /also needs about 1\.5 GB of working space/);
  assert.equal(estimateFit(4000, { gpu: null, ramMb: 8192 }).fit, "wont_fit");
});

test("measureLoaded separates fully-on-GPU, partial and CPU loads", () => {
  assert.equal(measureLoaded({ size: 4 * GB, size_vram: 4 * GB }).fit, "runs_great");
  assert.equal(measureLoaded({ size: 4 * GB, size_vram: 2 * GB }).fit, "runs");
  assert.equal(measureLoaded({ size: 4 * GB, size_vram: 0 }).fit, "runs");
});

test("probeToolCall passes only with value 7 and fails when the model answers in text", async () => {
  const good = await startStub(7);
  try {
    assert.equal((await probeToolCall(good.url, "chat:latest")).ok, true);
    assert.equal((await probeToolCall(good.url, "notools:latest")).ok, false);
  } finally {
    await good.close();
  }
  const wrong = await startStub(3);
  try {
    assert.equal((await probeToolCall(wrong.url, "chat:latest")).ok, false);
  } finally {
    await wrong.close();
  }
});

test("readLoaded reads /api/ps sizes", async () => {
  const stub = await startStub();
  try {
    const loaded = await readLoaded(stub.url);
    assert.equal(loaded[0]?.size_vram, 2 * GB);
  } finally {
    await stub.close();
  }
});

test("classifyModel prefers a stored measurement and marks no-tools models", () => {
  const machine = { gpu: null, ramMb: 32768 };
  const base = { name: "m", digest: "d1", sizeMb: 1000, capabilities: ["completion", "tools"] };
  assert.equal(classifyModel(base, machine).fit, "should_run");
  assert.equal(classifyModel(base, machine).measured, false);
  const stored = { digest: "d1", fit: "runs" as const, detail: "Loaded fully on the GPU", at: 1 };
  assert.deepEqual([classifyModel(base, machine, stored).fit, classifyModel(base, machine, stored).measured], ["runs", true]);
  assert.equal(classifyModel({ ...base, capabilities: ["completion"] }, machine).fit, "no_tools");
});

test("model_fit records survive a store reopen", async () => {
  const { Store } = await import("../packages/kernel/src/store.ts");
  const tmp = tempDir();
  try {
    const path = `${tmp.dir}/faraday.db`;
    const first = new Store(path);
    first.setModelFit({ digest: "sha256:x", fit: "wont_run", detail: "Load failed", at: 5 });
    const reopened = new Store(path);
    assert.deepEqual(reopened.getModelFit("sha256:x"), { digest: "sha256:x", fit: "wont_run", detail: "Load failed", at: 5 });
    assert.equal(reopened.getModelFit("missing"), undefined);
  } finally {
    tmp.cleanup();
  }
});

test("on a 16 GB card a 34 GB model is slow, not a likely fit, and what fits the card comes first", () => {
  const machine = { gpu: { name: "GPU", vendor: "nvidia" as const, vramMb: 16376 }, ramMb: 31_800 };
  const model = (name: string, sizeMb: number) => classifyModel({ name, digest: name, sizeMb, capabilities: ["completion", "tools"] }, machine);
  const list = bestFitFirst([model("large", 34 * 1024), model("small", 8 * 1024), model("huge", 60 * 1024), model("medium", 12 * 1024)]);
  assert.deepEqual(list.map((m) => [m.name, m.fit]), [["small", "should_run"], ["medium", "should_run"], ["large", "slow"], ["huge", "wont_fit"]]);
  assert.match(list[2]?.detail ?? "", /Too big for the graphics card.*slow/);
});

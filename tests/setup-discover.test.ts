import test from "node:test";
import assert from "node:assert/strict";
import { createFakeServer } from "./helpers/fakeServer.ts";
import type { AddressInfo } from "node:net";
import type { SetupMachine } from "../packages/protocol/src/index.ts";
import { DOWNLOAD_RESERVE_MB, PullManager, checkDiskForPull, discoverCandidates, ollamaModelName, pickQuantFile, validateQuant, validateRepo } from "../packages/kernel/src/setup/discover.ts";

const GB = 1024 * 1024 * 1024;
const machine: SetupMachine = { gpu: { name: "GPU", vendor: "nvidia", vramMb: 8192 }, ramMb: 16384, freeDiskMb: 200_000, checkedAt: 0 };

function serve(handler: (req: import("node:http").IncomingMessage, res: import("node:http").ServerResponse) => void): Promise<{ url: string; close: () => Promise<void> }> {
  const server = createFakeServer(handler);
  return new Promise((resolvePromise) => {
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address() as AddressInfo;
      resolvePromise({ url: `http://127.0.0.1:${port}`, close: () => new Promise<void>((done) => { server.closeAllConnections(); server.close(() => done()); }) });
    });
  });
}

test("validateRepo and validateQuant reject anything that is not a plain name", () => {
  assert.equal(validateRepo("bartowski/Llama-3.2-3B-Instruct-GGUF"), "bartowski/Llama-3.2-3B-Instruct-GGUF");
  for (const bad of ["../x/y", "a/b/c", "a b/c", "owner/repo;rm -rf", "owner", ""]) assert.throws(() => validateRepo(bad), /owner\/name/, bad);
  assert.equal(validateQuant("Q4_K_M"), "Q4_K_M");
  for (const bad of ["Q4_K_M; x", "../Q4", "latest", ""]) assert.throws(() => validateQuant(bad), /Quantization/, bad);
});

test("pickQuantFile prefers Q4_K_M, skips split parts and returns null without a match", () => {
  const files = [
    { path: "model-Q5_K_M.gguf", size: 5000 },
    { path: "model-Q4_K_M.gguf", size: 4000 },
    { path: "README.md", size: 10 },
  ];
  assert.deepEqual(pickQuantFile(files), { quant: "Q4_K_M", sizeBytes: 4000 });
  assert.deepEqual(pickQuantFile([{ path: "x-Q4_K_M-00001-of-00002.gguf", size: 1 }]), null);
  assert.deepEqual(pickQuantFile([{ path: "sub/x.Q8_0.gguf", size: 9 }]), null);
  assert.deepEqual(pickQuantFile([{ path: "sub/x.Q4_0.gguf", size: 9 }]), { quant: "Q4_0", sizeBytes: 9 });
});

test("ollamaModelName uses the hf.co form after validation", () => {
  assert.equal(ollamaModelName("owner/repo", "Q4_K_M"), "hf.co/owner/repo:Q4_K_M");
  assert.throws(() => ollamaModelName("owner/repo", "bad quant"));
});

test("checkDiskForPull keeps 10 GB spare", () => {
  assert.doesNotThrow(() => checkDiskForPull(2000, 2000 + DOWNLOAD_RESERVE_MB));
  assert.throws(() => checkDiskForPull(2000, 2000 + DOWNLOAD_RESERVE_MB - 1), /Not enough free disk/);
});

const ASKED = "/api/models?author=Qwen&";

test("discoverCandidates keeps repos whose Q4_K_M file is estimated to fit", async () => {
  const hf = await serve((req, res) => {
    const json = (body: unknown) => {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify(body));
    };
    if (req.url?.startsWith(ASKED)) {
      return json([{ id: "Qwen/one-GGUF", pipeline_tag: "text-generation" }, { id: "Qwen/two-GGUF", pipeline_tag: "text-generation" }, { id: "bad id/x" }]);
    }
    if (req.url?.startsWith("/api/models?")) return json([]);
    if (req.url === "/api/models/Qwen/one-GGUF/tree/main") return json([{ type: "file", path: "one-Q4_K_M.gguf", size: 2 * GB }]);
    if (req.url === "/api/models/Qwen/two-GGUF/tree/main") return json([{ type: "file", path: "two-Q4_K_M.gguf", size: 40 * GB }]);
    res.writeHead(404);
    res.end();
  });
  try {
    const { candidates: found } = await discoverCandidates({ machine, hfBase: hf.url });
    assert.deepEqual(found.map((c) => [c.repo, c.quant, c.fit]), [["Qwen/one-GGUF", "Q4_K_M", "should_run"]]);
    assert.equal(found[0]?.sizeMb, 2048);
  } finally {
    await hf.close();
  }
});

test("pickQuantFile skips the add-on files that sit beside a model, in subfolders too", () => {
  for (const path of ["dflash-M-30B-Q4_K_M.gguf", "mmproj-M-30B-Q4_K_M.gguf", "M-30B-mmproj.Q4_K_M.gguf", "dflash/M-30B-Q4_K_M.gguf", "draft/M-Q4_K_M.gguf", "M-30B-draft-Q4_K_M.gguf", "mtp-M-Q4_K_M.gguf"]) {
    assert.equal(pickQuantFile([{ path, size: 9 }]), null, path);
  }
  assert.deepEqual(pickQuantFile([{ path: "dflash-M-Q4_K_M.gguf", size: 2 }, { path: "M-Q4_K_M.gguf", size: 9 }]), { quant: "Q4_K_M", sizeBytes: 9 });
  assert.deepEqual(pickQuantFile([{ path: "M-35B-MTP-Q4_K_M.gguf", size: 9 }]), { quant: "Q4_K_M", sizeBytes: 9 });
});

test("discoverCandidates offers only chat models that are complete and not labelled uncensored", async () => {
  const listing = [
    { id: "Qwen/Chat-4B-GGUF", pipeline_tag: "text-generation" },
    { id: "Qwen/Vision-8B-GGUF", pipeline_tag: "image-text-to-text" },
    { id: "Qwen/Untagged-4B-GGUF", tags: ["gguf", "conversational"] },
    { id: "Qwen/Image-Maker-GGUF", pipeline_tag: "text-to-image" },
    { id: "Qwen/Speaker-GGUF", pipeline_tag: "text-to-speech" },
    { id: "Qwen/Mystery-GGUF" },
    { id: "Qwen/Chat-4B-Uncensored-GGUF", pipeline_tag: "text-generation" },
    { id: "Qwen/Chat-4B-abliterated-GGUF", pipeline_tag: "text-generation" },
    { id: "Qwen/Quiet-4B-GGUF", pipeline_tag: "text-generation", tags: ["heretic"] },
    { id: "Qwen/Huge-30B-GGUF", pipeline_tag: "text-generation" },
  ];
  const hf = await serve((req, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    if (req.url?.startsWith("/api/models?")) return res.end(JSON.stringify(req.url.startsWith(ASKED) ? listing : []));
    return res.end(JSON.stringify([{ type: "file", path: "model-Q4_K_M.gguf", size: 4 * GB }]));
  });
  try {
    const { candidates: found } = await discoverCandidates({ machine, hfBase: hf.url, limit: 20 });
    assert.deepEqual(found.map((c) => c.repo), ["Qwen/Chat-4B-GGUF", "Qwen/Vision-8B-GGUF", "Qwen/Untagged-4B-GGUF"]);
  } finally {
    await hf.close();
  }
});

test("PullManager streams progress to success and refuses a second start while running", async () => {
  const ollama = await serve((req, res) => {
    if (req.url === "/api/pull") {
      res.writeHead(200, { "content-type": "application/x-ndjson" });
      res.write(JSON.stringify({ status: "pulling manifest" }) + "\n");
      res.write(JSON.stringify({ status: "downloading", total: 4 * 1024 * 1024 * 1024, completed: 1024 * 1024 * 1024 }) + "\n");
      setTimeout(() => res.end(JSON.stringify({ status: "success" }) + "\n"), 50);
      return;
    }
    res.writeHead(404);
    res.end();
  });
  try {
    const pulls = new PullManager(ollama.url);
    const started = pulls.start({ repo: "owner/repo", quant: "Q4_K_M", sizeMb: 4096, freeDiskMb: 100_000 });
    assert.equal(started.status, "running");
    assert.equal(started.model, "hf.co/owner/repo:Q4_K_M");
    assert.throws(() => pulls.start({ repo: "owner/repo", quant: "Q4_K_M", sizeMb: 1, freeDiskMb: 100_000 }), /already running/);
    let state = pulls.state();
    for (let i = 0; i < 50 && state.status === "running"; i++) {
      await new Promise((r) => setTimeout(r, 20));
      state = pulls.state();
    }
    assert.equal(state.status, "done");
    assert.equal(state.totalMb, 4096);
    assert.equal(state.completedMb, 1024);
  } finally {
    await ollama.close();
  }
});

test("PullManager cancel aborts a stalled download and refuses when disk is short", async () => {
  const ollama = await serve(() => {
    // Never finishes: the stream stays open until the client aborts.
  });
  try {
    const pulls = new PullManager(ollama.url);
    assert.throws(() => pulls.start({ repo: "owner/repo", quant: "Q4_K_M", sizeMb: 5000, freeDiskMb: 5000 }), /Not enough free disk/);
    pulls.start({ repo: "owner/repo", quant: "Q4_K_M", sizeMb: 100, freeDiskMb: 100_000 });
    await new Promise((r) => setTimeout(r, 50));
    pulls.cancel();
    let state = pulls.state();
    for (let i = 0; i < 50 && state.status === "running"; i++) {
      await new Promise((r) => setTimeout(r, 20));
      state = pulls.state();
    }
    assert.equal(state.status, "cancelled");
    assert.match(state.message ?? "", /Partial data may remain/);
    assert.match(state.message ?? "", /ollama rm /);
  } finally {
    await ollama.close();
  }
});

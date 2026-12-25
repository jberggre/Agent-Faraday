import test from "node:test";
import assert from "node:assert/strict";
import type { AddressInfo } from "node:net";
import { createFakeServer } from "./helpers/fakeServer.ts";
import type { SetupMachine } from "../packages/protocol/src/index.ts";
import { suggestionsFor } from "../packages/kernel/src/setup/starters.ts";
import { friendlyError } from "../apps/web/src/setup/useSetup.ts";
import { discoverCandidates } from "../packages/kernel/src/setup/discover.ts";

const GB = 1024 * 1024 * 1024;
const card = (vramMb: number, ramMb = 32_000): SetupMachine => ({ gpu: { name: "GPU", vendor: "nvidia", vramMb }, ramMb, freeDiskMb: 500_000, checkedAt: 0 });
const names = (list: ReturnType<typeof suggestionsFor>) => list.map((s) => s.name);

test("a 16 GB card gets several good choices with one recommendation", () => {
  const list = suggestionsFor(card(16_376), []);
  assert.ok(list.filter((s) => s.fit === "should_run").length >= 3, names(list).join());
  assert.ok(list.length <= 6, names(list).join());
  assert.deepEqual(list.filter((s) => s.recommended).map((s) => s.name), ["gemma4:12b"]);
  assert.equal(list[0]?.name, "gemma4:12b");
  for (const s of list) assert.ok(s.publisher && s.license && s.note, s.name);
  assert.equal(list.find((s) => s.name === "qwen3.8:27b")?.fit, "slow", "a model bigger than the card is marked, not hidden");
});

test("an installed model is shown as installed", () => {
  const list = suggestionsFor(card(16_376), ["gemma4:12b"]);
  assert.equal(list.find((s) => s.name === "gemma4:12b")?.installed, true);
  assert.equal(list.find((s) => s.name === "qwen3.5:9b")?.installed, false);
});

test("a small computer gets small models and still one recommendation", () => {
  for (const machine of [card(8192, 16_000), { ...card(0, 16_000), gpu: null }, card(4096, 8000)]) {
    const list = suggestionsFor(machine, []);
    const picked = list.filter((s) => s.recommended);
    assert.equal(picked.length, 1, names(list).join());
    assert.equal(picked[0]?.fit, "should_run");
    assert.ok(list.length <= 6);
  }
});

type Listed = { id: string; tags?: string[]; pipeline_tag?: string };

async function hub(byAuthor: Record<string, Listed[] | "fail">, run: (url: string, asked: string[]) => Promise<void>): Promise<void> {
  const asked: string[] = [];
  const server = createFakeServer((req, res) => {
    const url = new URL(req.url ?? "/", "http://x");
    asked.push(url.pathname);
    const list = url.pathname === "/api/models" ? (byAuthor[url.searchParams.get("author") ?? ""] ?? []) : [{ type: "file", path: "m-Q4_K_M.gguf", size: 4 * GB }];
    res.writeHead(list === "fail" ? 500 : 200, { "content-type": "application/json" });
    res.end(JSON.stringify(list === "fail" ? {} : list));
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  try {
    await run(`http://127.0.0.1:${(server.address() as AddressInfo).port}`, asked);
  } finally {
    server.closeAllConnections();
    await new Promise<void>((done) => server.close(() => done()));
  }
}

const chat = (id: string, ...tags: string[]): Listed => ({ id, pipeline_tag: "text-generation", tags: ["license:apache-2.0", ...tags] });

test("the online search only offers models from known makers", async () => {
  await hub(
    {
      unsloth: [
        chat("unsloth/Mistral-Small-9B-GGUF", "base_model:quantized:mistralai/Mistral-Small-9B"),
        chat("unsloth/Odd-9B-GGUF", "base_model:quantized:someone/Odd-9B"),
        chat("unsloth/NoBase-9B-GGUF"),
      ],
      "ibm-granite": [chat("ibm-granite/granite-9.9-8b-GGUF")],
      Eas00000n: [chat("Eas00000n/RepressedMouse")],
    },
    async (url) => {
      const { candidates, partial } = await discoverCandidates({ machine: card(16_376), hfBase: url });
      assert.deepEqual(candidates.map((c) => c.repo).sort(), ["ibm-granite/granite-9.9-8b-GGUF", "unsloth/Mistral-Small-9B-GGUF"]);
      assert.equal(candidates.find((c) => c.repo.startsWith("unsloth"))?.publisher, "Mistral AI");
      assert.equal(candidates[0]?.license, "apache-2.0");
      assert.equal(partial, false);
    },
  );
});

test("the online search skips installed models, repeats and what the built-in list already has", async () => {
  await hub(
    {
      unsloth: [
        chat("unsloth/Phi-9-GGUF", "base_model:quantized:microsoft/Phi-9"),
        chat("unsloth/gemma-4-12B-it-GGUF", "base_model:quantized:google/gemma-4-12B-it"),
        chat("unsloth/Nemo-9B-GGUF", "base_model:quantized:nvidia/Nemo-9B"),
      ],
      bartowski: [chat("bartowski/Phi-9-GGUF", "base_model:quantized:microsoft/Phi-9")],
    },
    async (url) => {
      const { candidates } = await discoverCandidates({ machine: card(16_376), hfBase: url, installed: ["hf.co/unsloth/Nemo-9B-GGUF:Q4_K_M"] });
      assert.deepEqual(candidates.map((c) => c.repo), ["unsloth/Phi-9-GGUF"]);
    },
  );
});

test("the online search says when part of it failed, and fails when all of it did", async () => {
  await hub({ Qwen: "fail", google: [chat("google/gemma-9-4b-GGUF")] }, async (url) => {
    const found = await discoverCandidates({ machine: card(16_376), hfBase: url });
    assert.equal(found.partial, true);
    assert.equal(found.candidates.length, 1);
  });
  await assert.rejects(discoverCandidates({ machine: card(16_376), hfBase: "http://127.0.0.1:1", timeoutMs: 500 }));
});

test("a failed search names Hugging Face, not Ollama", () => {
  assert.match(friendlyError("Could not reach Hugging Face: fetch failed"), /^Could not reach Hugging Face/);
  assert.match(friendlyError("Ollama did not answer: fetch failed"), /^Ollama is not running/);
});

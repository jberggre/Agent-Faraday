import test from "node:test";
import assert from "node:assert/strict";
import { AnthropicAdapter, OpenAiCompatibleAdapter, type ProviderCallInfo } from "../packages/kernel/src/models.ts";
import type { Workspace } from "../packages/protocol/src/index.ts";

const KEY = "sk-test-HOOKSECRET-0001";
const workspace: Workspace = { id: "ws_hook", name: "hook", path: "/tmp/faraday-hook-ws", isGit: false, private: false, createdAt: 1 };
const request = { messages: [{ role: "user" as const, content: "hello" }], tools: [], workspace, mode: "ask", privateMode: false, timeoutMs: 5000 };

function fakeFetch(t: { after: (fn: () => void) => void }, respond: () => Response): void {
  const original = globalThis.fetch;
  globalThis.fetch = (async () => respond()) as typeof fetch;
  t.after(() => {
    globalThis.fetch = original;
  });
}

function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
}

test("without an observer the adapters behave as before", async (t) => {
  fakeFetch(t, () => json({ choices: [{ message: { content: "ok" } }] }));
  const adapter = new OpenAiCompatibleAdapter("hook-a", "https://example.invalid/v1", "m", "UNUSED", undefined, () => KEY);
  assert.equal((await adapter.chat(request)).text, "ok");
});

test("a success reports ids, status, headers and token counts, never the key", async (t) => {
  fakeFetch(t, () => json({ id: "gen-1", choices: [{ message: { content: "ok" } }], usage: { prompt_tokens: 11, completion_tokens: 4 } },
    200, { "x-ratelimit-remaining-requests": "99" }));
  const seen: ProviderCallInfo[] = [];
  const adapter = new OpenAiCompatibleAdapter("hook-b", "https://example.invalid/v1", "m", "UNUSED", undefined, () => KEY, (i) => seen.push(i));
  await adapter.chat(request);
  assert.equal(seen.length, 1);
  assert.equal(seen[0].providerId, "hook-b");
  assert.equal(seen[0].status, 200);
  assert.equal(seen[0].responseId, "gen-1");
  assert.equal(seen[0].tokensIn, 11);
  assert.equal(seen[0].tokensOut, 4);
  assert.equal(seen[0].headers.get("x-ratelimit-remaining-requests"), "99");
  const text = JSON.stringify({ ...seen[0], headers: [...seen[0].headers.entries()] });
  assert.ok(!text.includes(KEY));
});

test("a 429 is reported before the error is thrown; a 401 is not reported; a throwing observer is ignored", async (t) => {
  let status = 429;
  fakeFetch(t, () => new Response("slow down", { status, headers: { "retry-after": "60" } }));
  const seen: ProviderCallInfo[] = [];
  const adapter = new OpenAiCompatibleAdapter("hook-c", "https://example.invalid/v1", "m", "UNUSED", undefined, () => KEY, (i) => seen.push(i));
  await assert.rejects(adapter.chat(request), /HTTP 429/);
  assert.equal(seen.length, 1);
  assert.equal(seen[0].status, 429);
  assert.equal(seen[0].headers.get("retry-after"), "60");
  status = 401;
  const quiet = new OpenAiCompatibleAdapter("hook-d", "https://example.invalid/v1", "m", "UNUSED", undefined, () => KEY, (i) => seen.push(i));
  await assert.rejects(quiet.chat(request), /401/);
  assert.equal(seen.length, 1);
  status = 200;
  fakeFetch(t, () => json({ choices: [{ message: { content: "fine" } }] }));
  const loud = new OpenAiCompatibleAdapter("hook-e", "https://example.invalid/v1", "m", "UNUSED", undefined, () => KEY, () => { throw new Error("boom"); });
  assert.equal((await loud.chat(request)).text, "fine");
});

test("the Anthropic adapter reports through the same hook", async (t) => {
  fakeFetch(t, () => json({ id: "msg_1", content: [{ type: "text", text: "ok" }], usage: { input_tokens: 7, output_tokens: 3 } }));
  const seen: ProviderCallInfo[] = [];
  const adapter = new AnthropicAdapter("hook-f", "https://example.invalid/v1", "m", "UNUSED", undefined, () => KEY, (i) => seen.push(i));
  await adapter.chat(request);
  assert.equal(seen[0].responseId, "msg_1");
  assert.equal(seen[0].tokensIn, 7);
});

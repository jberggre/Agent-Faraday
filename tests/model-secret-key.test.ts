import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import {
  AnthropicAdapter,
  ModelUnavailableError,
  OpenAiCompatibleAdapter,
  providerNeedsSignIn,
  storeThenEnv,
} from "../packages/kernel/src/models.ts";
import { SecretStore } from "../packages/kernel/src/secrets/secretStore.ts";
import type { Workspace } from "../packages/protocol/src/index.ts";

const workspace: Workspace = {
  id: "ws_secret_key",
  name: "secret-key",
  path: "/tmp/faraday-secret-key-workspace",
  isGit: false,
  private: false,
  createdAt: 1,
};

const request = { messages: [{ role: "user" as const, content: "hello" }], tools: [], workspace, mode: "ask", privateMode: false, timeoutMs: 5000 };

interface Seen {
  url: string;
  headers: Record<string, string>;
}

// Replaces global fetch for one test. Each call records the URL and headers,
// then answers with the given status.
function fakeFetch(t: { after: (fn: () => void) => void }, status: number): Seen[] {
  const seen: Seen[] = [];
  const original = globalThis.fetch;
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const headers = Object.fromEntries(Object.entries((init?.headers ?? {}) as Record<string, string>).map(([k, v]) => [k.toLowerCase(), v]));
    seen.push({ url: String(input), headers });
    if (status !== 200) return new Response("nope", { status });
    return new Response(JSON.stringify({ choices: [{ message: { content: "ok" } }], content: [{ type: "text", text: "ok" }] }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  t.after(() => {
    globalThis.fetch = original;
  });
  return seen;
}

function tempStore(t: { after: (fn: () => void) => void }): SecretStore {
  const dir = mkdtempSync(join(tmpdir(), "model-secret-key-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return new SecretStore(dir);
}

test("a key saved in the secret store is sent as the bearer header", async (t) => {
  const envName = "FARADAY_TEST_STORE_ONLY_KEY";
  delete process.env[envName];
  const store = tempStore(t);
  store.set("groq", "gsk_store_only_value");
  const seen = fakeFetch(t, 200);
  const adapter = new OpenAiCompatibleAdapter("groq", "https://api.example.test/v1", "model-a", envName, "groq", storeThenEnv(store));
  const response = await adapter.chat(request);
  assert.equal(response.text, "ok");
  assert.equal(seen.length, 1);
  assert.equal(seen[0].headers.authorization, "Bearer gsk_store_only_value");
});

test("the secret store wins over the environment variable", async (t) => {
  const envName = "FARADAY_TEST_STORE_WINS_KEY";
  process.env[envName] = "env_value_loses";
  t.after(() => delete process.env[envName]);
  const store = tempStore(t);
  store.set("groq", "store_value_wins");
  const seen = fakeFetch(t, 200);
  const adapter = new OpenAiCompatibleAdapter("groq", "https://api.example.test/v1", "model-a", envName, "groq", storeThenEnv(store));
  await adapter.chat(request);
  assert.equal(seen[0].headers.authorization, "Bearer store_value_wins");
});

test("the environment variable is used when the store has no entry", async (t) => {
  const envName = "FARADAY_TEST_ENV_FALLBACK_KEY";
  process.env[envName] = "env_value_used";
  t.after(() => delete process.env[envName]);
  const store = tempStore(t);
  const seen = fakeFetch(t, 200);
  const adapter = new OpenAiCompatibleAdapter("groq", "https://api.example.test/v1", "model-a", envName, "groq", storeThenEnv(store));
  await adapter.chat(request);
  assert.equal(seen[0].headers.authorization, "Bearer env_value_used");
});

test("with neither a stored key nor the environment variable, the call throws ModelUnavailableError", async (t) => {
  const envName = "FARADAY_TEST_NO_KEY_AT_ALL";
  delete process.env[envName];
  const store = tempStore(t);
  const seen = fakeFetch(t, 200);
  const adapter = new OpenAiCompatibleAdapter("groq", "https://api.example.test/v1", "model-a", envName, "groq", storeThenEnv(store));
  assert.equal(await adapter.available(), false);
  await assert.rejects(adapter.chat(request), (error: unknown) => error instanceof ModelUnavailableError);
  assert.equal(seen.length, 0);
});

test("a 401 marks the provider needs sign-in and the next call does not retry", async (t) => {
  const envName = "FARADAY_TEST_REVOKED_KEY";
  delete process.env[envName];
  const store = tempStore(t);
  store.set("revoked-provider", "gsk_revoked_value");
  const seen = fakeFetch(t, 401);
  const adapter = new OpenAiCompatibleAdapter("revoked-provider", "https://api.example.test/v1", "model-a", envName, "revoked-provider", storeThenEnv(store));
  await assert.rejects(adapter.chat(request), (error: unknown) => error instanceof ModelUnavailableError && /needs sign-in/.test(error.message));
  assert.equal(providerNeedsSignIn("revoked-provider"), true);
  assert.equal(await adapter.available(), false);
  const callsAfterFirst = seen.length;
  await assert.rejects(adapter.chat(request), (error: unknown) => error instanceof ModelUnavailableError);
  assert.equal(seen.length, callsAfterFirst, "no second request is sent after a 401");
});

test("an Anthropic-style 401 also marks needs sign-in", async (t) => {
  const envName = "FARADAY_TEST_ANTHROPIC_REVOKED";
  delete process.env[envName];
  const store = tempStore(t);
  store.set("anthropic-revoked", "sk-ant-revoked-value");
  const seen = fakeFetch(t, 401);
  const adapter = new AnthropicAdapter("anthropic-revoked", "https://api.example.test/v1", "model-a", envName, "anthropic-revoked", storeThenEnv(store));
  await assert.rejects(adapter.chat(request), (error: unknown) => error instanceof ModelUnavailableError && /needs sign-in/.test(error.message));
  assert.equal(seen.length, 1);
  assert.equal(seen[0].headers["x-api-key"], "sk-ant-revoked-value");
  assert.equal(providerNeedsSignIn("anthropic-revoked"), true);
});

test("two providers on the same base URL each use their own stored key", async (t) => {
  const store = tempStore(t);
  store.set("provider-one", "key_for_provider_one");
  store.set("provider-two", "key_for_provider_two");
  const seen = fakeFetch(t, 200);
  const base = "https://shared.example.test/v1";
  const one = new OpenAiCompatibleAdapter("provider-one", base, "model-a", "FARADAY_TEST_SHARED_ONE", "provider-one", storeThenEnv(store));
  const two = new OpenAiCompatibleAdapter("provider-two", base, "model-a", "FARADAY_TEST_SHARED_TWO", "provider-two", storeThenEnv(store));
  await one.chat(request);
  await two.chat(request);
  assert.equal(seen[0].headers.authorization, "Bearer key_for_provider_one");
  assert.equal(seen[1].headers.authorization, "Bearer key_for_provider_two");
});

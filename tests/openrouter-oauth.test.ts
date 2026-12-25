// OpenRouter OAuth (PKCE): start URL shape, refused states, expiry, and the callback route.
// Fakes only: no network, no real key. The exchange is replaced by a stubbed fetch.
import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { startOpenRouterAuth, finishOpenRouterAuth, isLocalCallback } from "../packages/kernel/src/secrets/openrouterOauth.ts";
import { SecretStore } from "../packages/kernel/src/secrets/secretStore.ts";
import { routeProviders } from "../apps/daemon/src/providerRoutes.ts";
import { tempDir } from "./helpers.ts";

const FAKE_KEY = "sk-or-fake-oauth-key-000111";
const CALLBACK = "http://127.0.0.1:4321/api/providers/openrouter/oauth/callback";
const T0 = "2026-12-20T10:00:00.000Z";
const minutesAfter = (minutes: number): string => new Date(Date.parse(T0) + minutes * 60_000).toISOString();

function fakeExchange(calls: string[][]) {
  return async (code: string, verifier: string) => {
    calls.push([code, verifier]);
    return { key: FAKE_KEY };
  };
}

test("start URL: S256 challenge, callback_url, and the challenge matches the verifier", async () => {
  const started = startOpenRouterAuth(CALLBACK, T0);
  const url = new URL(started.url);
  assert.equal(url.origin + url.pathname, "https://openrouter.ai/auth");
  // The doc's callback carries only "code", so the state travels inside callback_url.
  const callback = new URL(url.searchParams.get("callback_url") ?? "");
  assert.equal(callback.origin + callback.pathname, CALLBACK);
  assert.equal(callback.searchParams.get("state"), started.state);
  assert.equal(url.searchParams.get("code_challenge_method"), "S256");
  const challenge = url.searchParams.get("code_challenge") ?? "";
  assert.match(challenge, /^[A-Za-z0-9_-]{43}$/);
  assert.ok(started.state.length >= 32);

  // The verifier is handed to the exchange; its S256 hash must equal the challenge.
  const calls: string[][] = [];
  const dir = tempDir();
  try {
    const result = await finishOpenRouterAuth(
      { state: started.state, code: "code-1" },
      { exchange: fakeExchange(calls), save: () => {}, now: T0 },
    );
    assert.equal(result, "saved");
    const verifier = calls[0]?.[1] ?? "";
    assert.equal(createHash("sha256").update(verifier).digest("base64url"), challenge);
  } finally {
    dir.cleanup();
  }
});

test("a reused state is refused and saves nothing the second time", async () => {
  const started = startOpenRouterAuth(CALLBACK, T0);
  const saved: string[] = [];
  const deps = { exchange: fakeExchange([]), save: (key: string) => void saved.push(key), now: T0 };
  assert.equal(await finishOpenRouterAuth({ state: started.state, code: "c" }, deps), "saved");
  assert.equal(await finishOpenRouterAuth({ state: started.state, code: "c" }, deps), "refused");
  assert.deepEqual(saved, [FAKE_KEY]);
});

test("an unknown state is refused and saves nothing", async () => {
  const saved: string[] = [];
  const deps = { exchange: fakeExchange([]), save: (key: string) => void saved.push(key), now: T0 };
  assert.equal(await finishOpenRouterAuth({ state: "not-a-real-state", code: "c" }, deps), "refused");
  assert.deepEqual(saved, []);
});

test("a state older than 10 minutes is refused and saves nothing", async () => {
  const started = startOpenRouterAuth(CALLBACK, T0);
  const saved: string[] = [];
  const deps = { exchange: fakeExchange([]), save: (key: string) => void saved.push(key), now: minutesAfter(10.5) };
  assert.equal(await finishOpenRouterAuth({ state: started.state, code: "c" }, deps), "refused");
  assert.deepEqual(saved, []);
});

test("a failed exchange refuses and saves nothing", async () => {
  const started = startOpenRouterAuth(CALLBACK, T0);
  const saved: string[] = [];
  const deps = {
    exchange: async () => {
      throw new Error("upstream said no");
    },
    save: (key: string) => void saved.push(key),
    now: T0,
  };
  assert.equal(await finishOpenRouterAuth({ state: started.state, code: "c" }, deps), "refused");
  assert.deepEqual(saved, []);
});

test("only http localhost or 127.0.0.1 callbacks are accepted", () => {
  assert.equal(isLocalCallback(CALLBACK), true);
  assert.equal(isLocalCallback("http://localhost:4321/api/providers/openrouter/oauth/callback"), true);
  assert.equal(isLocalCallback("https://127.0.0.1:4321/api/providers/openrouter/oauth/callback"), false);
  assert.equal(isLocalCallback("http://example.com/api/providers/openrouter/oauth/callback"), false);
  assert.equal(isLocalCallback("http://127.0.0.1.example.com/x"), false);
  assert.throws(() => startOpenRouterAuth("http://10.0.2.5:4321/cb", T0));
});

test("routes: start returns a URL; callback saves the key, redirects, and never leaks the key", async () => {
  const dir = tempDir();
  const audits: string[] = [];
  const dataDir = join(dir.dir, "data");
  mkdirSync(dataDir, { recursive: true });
  const config = { config: { models: { providers: [] } } };
  const service = {
    dataDir,
    config,
    audit: (_kind: string, text: string) => void audits.push(text),
  };
  const origin = "http://127.0.0.1:4321";
  const realFetch = globalThis.fetch;
  const bodies: string[] = [];
  globalThis.fetch = (async (_input: unknown, init?: { body?: string }) => {
    bodies.push(String(init?.body ?? ""));
    return new Response(JSON.stringify({ key: FAKE_KEY }), { status: 200, headers: { "content-type": "application/json" } });
  }) as typeof fetch;
  try {
    const start = await routeProviders(service as never, "POST", "/api/providers/openrouter/oauth/start", {}, { origin, query: new URLSearchParams() });
    assert.equal(start?.status, 200);
    const url = String((start?.body as { url: string }).url);
    const state = new URL(new URL(url).searchParams.get("callback_url") ?? "").searchParams.get("state") ?? "";
    assert.ok(state.length > 0);

    const cb = await routeProviders(service as never, "GET", "/api/providers/openrouter/oauth/callback", {}, {
      origin,
      query: new URLSearchParams({ code: "auth-code-1", state }),
    });
    assert.equal(cb?.status, 302);
    assert.equal(cb?.redirect, `${origin}/#providers`);

    const surfaces = [cb?.redirect ?? "", JSON.stringify(cb?.body ?? {}), audits.join("\n")];
    for (const text of surfaces) assert.ok(!text.includes(FAKE_KEY), "key leaked");
    assert.equal(new SecretStore(dataDir).get("openrouter"), FAKE_KEY);

    // The exchange body carries the verifier and method, as the OpenRouter page describes.
    const sent = JSON.parse(bodies[0] ?? "{}") as Record<string, unknown>;
    assert.equal(sent.code, "auth-code-1");
    assert.equal(sent.code_challenge_method, "S256");
    assert.equal(typeof sent.code_verifier, "string");

    // Replaying the same callback is refused and the route does not save again.
    const replay = await routeProviders(service as never, "GET", "/api/providers/openrouter/oauth/callback", {}, {
      origin,
      query: new URLSearchParams({ code: "auth-code-1", state }),
    });
    assert.equal(replay?.status, 400);
  } finally {
    globalThis.fetch = realFetch;
    dir.cleanup();
  }
});

test("routes: callback from a non-local origin is refused", async () => {
  const dir = tempDir();
  try {
    const service = { dataDir: dir.dir, config: { config: { models: { providers: [] } } }, audit: () => {} };
    const res = await routeProviders(service as never, "POST", "/api/providers/openrouter/oauth/start", {}, {
      origin: "http://example.com",
      query: new URLSearchParams(),
    });
    assert.equal(res?.status, 400);
  } finally {
    dir.cleanup();
  }
});

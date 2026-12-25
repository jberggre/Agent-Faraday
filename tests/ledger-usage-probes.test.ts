import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { LedgerStore } from "../packages/kernel/src/ledger/ledgerStore.ts";
import { migrateLedger } from "../packages/kernel/src/ledger/schema.ts";
import { seedRoutingConfig } from "../packages/kernel/src/ledger/seed.ts";
import {
  OPENROUTER_KEY_URL,
  parseResetDuration,
  probeOpenRouterKey,
  recordGatewayUsage,
  recordLimitError,
  recordLimitReset,
  recordRateLimitHeaders,
} from "../packages/kernel/src/ledger/usageProbes.ts";
import { handleProviderCall } from "../packages/kernel/src/ledger/usageLearning.ts";

const NOW = "2026-12-20T12:00:00.000Z";
const KEY = "sk-or-v1-SECRETKEYVALUE0123456789";

function seeded(): LedgerStore {
  const db = new DatabaseSync(":memory:");
  migrateLedger(db);
  seedRoutingConfig(db, NOW);
  return new LedgerStore(db);
}

function addPool(store: LedgerStore, id: string, provider: string, windows: Array<{ name: string; unit: string; anchor: string; lengthMs?: number; limit?: number; source?: string }>): void {
  store.db.prepare("INSERT INTO pool (id, label, kind) VALUES (?, ?, 'free')").run(id, id);
  store.db.prepare("INSERT INTO pool_member (pool_id, provider, model) VALUES (?, ?, '*')").run(id, provider);
  for (const w of windows) {
    store.db.prepare(
      `INSERT INTO pool_window (id, pool_id, name, unit, limit_value, limit_source, anchor_kind, length_ms)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
    ).run(`${id}:${w.name}`, id, w.name, w.unit, w.limit ?? 1000, w.source ?? "estimated", w.anchor, w.lengthMs ?? null);
  }
}

function windowUsed(store: LedgerStore, provider: string, name: string, at = NOW): number | undefined {
  for (const p of store.windowsFor(provider, "m", at)) {
    const w = p.windows.find((x) => x.name === name);
    if (w) return w.used;
  }
  return undefined;
}

function corrections(store: LedgerStore): Array<Record<string, unknown>> {
  return store.db.prepare("SELECT * FROM usage_correction ORDER BY id").all() as Array<Record<string, unknown>>;
}

function dumpAll(store: LedgerStore): string {
  const tables = store.db.prepare("SELECT name FROM sqlite_master WHERE type = 'table'").all() as Array<{ name: string }>;
  return tables.map((t) => JSON.stringify(store.db.prepare(`SELECT * FROM "${t.name}"`).all())).join("\n");
}

type Call = { url: string; init?: RequestInit };

function fakeFetch(respond: () => Response | Promise<Response>): { fetch: typeof fetch; calls: Call[] } {
  const calls: Call[] = [];
  const fn = (async (input: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return respond();
  }) as typeof fetch;
  return { fetch: fn, calls };
}

function keyBody(data: Record<string, unknown>): Response {
  return new Response(JSON.stringify({ data }), { status: 200, headers: { "content-type": "application/json" } });
}

test("parseResetDuration reads Go-style durations, bare seconds and ms", () => {
  assert.equal(parseResetDuration("6m0s"), 360_000);
  assert.equal(parseResetDuration("2m59.56s"), 179_560);
  assert.equal(parseResetDuration("7.66s"), 7_660);
  assert.equal(parseResetDuration("1h2m3s"), 3_723_000);
  assert.equal(parseResetDuration("500ms"), 500);
  assert.equal(parseResetDuration("30"), 30_000);
  assert.equal(parseResetDuration("soon"), undefined);
  assert.equal(parseResetDuration(""), undefined);
});

test("probeOpenRouterKey calls the key endpoint with a bearer key and records the daily free remaining", async () => {
  const store = seeded();
  const f = fakeFetch(() => keyBody({ label: KEY.slice(0, 12), limit: null, limit_remaining: null, usage: 0,
    free_model_daily_requests: { used: 10, limit: 50, remaining: 40 } }));
  const n = await probeOpenRouterKey(f.fetch, KEY, NOW, store, "pool-openrouter-free");
  assert.equal(n, 1);
  assert.equal(f.calls.length, 1);
  assert.equal(f.calls[0].url, OPENROUTER_KEY_URL);
  assert.equal(f.calls[0].url, "https://openrouter.ai/api/v1/key");
  assert.equal((f.calls[0].init?.headers as Record<string, string>).authorization, `Bearer ${KEY}`);
  const rows = corrections(store);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].source, "probe");
  assert.equal(rows[0].remaining, 40);
  assert.equal(windowUsed(store, "openrouter", "daily"), 10);
  assert.ok(!dumpAll(store).includes(KEY.slice(0, 12)), "the key label is never stored");
});

test("probeOpenRouterKey records nothing when the response has no remaining figure", async () => {
  const store = seeded();
  const f = fakeFetch(() => keyBody({ limit: null, limit_remaining: null, usage: 3 }));
  assert.equal(await probeOpenRouterKey(f.fetch, KEY, NOW, store, "pool-openrouter-free"), 0);
  assert.equal(corrections(store).length, 0);
});

test("dollar credit goes only to a usd window, never into a requests window", async () => {
  const store = seeded();
  addPool(store, "pool-or-credit", "openrouter-paid", [{ name: "credit", unit: "usd", anchor: "fixed", limit: 10 }]);
  const f = fakeFetch(() => keyBody({ limit: 10, limit_remaining: 7.5, limit_reset: "2026-12-31T00:00:00Z" }));
  assert.equal(await probeOpenRouterKey(f.fetch, KEY, NOW, store, "pool-openrouter-free"), 0);
  assert.equal(corrections(store).length, 0);
  assert.equal(await probeOpenRouterKey(f.fetch, KEY, NOW, store, "pool-or-credit"), 1);
  const rows = corrections(store);
  assert.equal(rows[0].remaining, 7.5);
  assert.equal(rows[0].reset_at, "2026-12-31T00:00:00.000Z");
});

test("a failing probe records nothing, never throws and never repeats the key", async () => {
  const store = seeded();
  const logs: string[] = [];
  const thrower = fakeFetch(() => { throw new Error(`connect failed for Bearer ${KEY}`); });
  assert.equal(await probeOpenRouterKey(thrower.fetch, KEY, NOW, store, "pool-openrouter-free", (m) => logs.push(m)), 0);
  const store2 = seeded();
  const bad = fakeFetch(() => new Response(`bad key ${KEY}`, { status: 401 }));
  assert.equal(await probeOpenRouterKey(bad.fetch, KEY, NOW, store2, "pool-openrouter-free", (m) => logs.push(m)), 0);
  const store3 = seeded();
  const junk = fakeFetch(() => new Response(`not json ${KEY}`, { status: 200 }));
  assert.equal(await probeOpenRouterKey(junk.fetch, KEY, NOW, store3, "pool-openrouter-free", (m) => logs.push(m)), 0);
  for (const s of [store, store2, store3]) {
    assert.equal(corrections(s).length, 0);
    assert.ok(!dumpAll(s).includes(KEY));
  }
  assert.ok(logs.length > 0);
  for (const line of logs) assert.ok(!line.includes(KEY), `log leaked the key: ${line}`);
});

test("probes run at most once per 5 minutes per pool, failures included", async () => {
  const store = seeded();
  const f = fakeFetch(() => keyBody({ free_model_daily_requests: { used: 1, limit: 50, remaining: 49 } }));
  await probeOpenRouterKey(f.fetch, KEY, NOW, store, "pool-openrouter-free");
  await probeOpenRouterKey(f.fetch, KEY, "2026-12-20T12:04:59.000Z", store, "pool-openrouter-free");
  assert.equal(f.calls.length, 1);
  await probeOpenRouterKey(f.fetch, KEY, "2026-12-20T12:05:00.000Z", store, "pool-openrouter-free");
  assert.equal(f.calls.length, 2);
  const other = seeded();
  const failing = fakeFetch(() => { throw new Error("down"); });
  await probeOpenRouterKey(failing.fetch, KEY, NOW, other, "pool-openrouter-free");
  await probeOpenRouterKey(failing.fetch, KEY, "2026-12-20T12:01:00.000Z", other, "pool-openrouter-free");
  assert.equal(failing.calls.length, 1);
});

test("recordRateLimitHeaders accepts both spellings and parses reset durations", () => {
  const a = seeded();
  addPool(a, "pool-groq", "groq", [
    { name: "daily requests", unit: "requests", anchor: "fixed", limit: 1000 },
    { name: "tokens", unit: "tokens_in", anchor: "fixed", limit: 100_000 },
  ]);
  const n = recordRateLimitHeaders(a, "pool-groq", new Headers({
    "x-ratelimit-remaining-requests": "990",
    "x-ratelimit-reset-requests": "6m0s",
    "x-ratelimit-remaining-tokens": "99000",
    "x-ratelimit-reset-tokens": "90",
  }), NOW);
  assert.equal(n, 2);
  const rows = corrections(a);
  assert.equal(rows.length, 2);
  assert.deepEqual(rows.map((r) => r.source), ["probe", "probe"]);
  assert.ok(rows.some((r) => r.remaining === 990 && r.reset_at === "2026-12-20T12:06:00.000Z"));
  assert.ok(rows.some((r) => r.remaining === 99000 && r.reset_at === "2026-12-20T12:01:30.000Z"));

  const b = seeded();
  addPool(b, "pool-groq", "groq", [{ name: "daily requests", unit: "requests", anchor: "fixed", limit: 1000 }]);
  assert.equal(recordRateLimitHeaders(b, "pool-groq", new Headers({
    "x-ratelimit-requests-remaining": "12",
    "x-ratelimit-requests-reset": "30",
  }), NOW), 1);
  assert.equal(corrections(b)[0].remaining, 12);
});

test("recordRateLimitHeaders records nothing for junk, rolling-only or ambiguous windows, and is rate limited", () => {
  const s = seeded();
  addPool(s, "pool-x", "x", [
    { name: "a", unit: "requests", anchor: "fixed" },
    { name: "b", unit: "requests", anchor: "fixed" },
  ]);
  assert.equal(recordRateLimitHeaders(s, "pool-x", new Headers({ "x-ratelimit-remaining-requests": "5", "x-ratelimit-reset-requests": "60" }), NOW), 0);
  assert.equal(recordRateLimitHeaders(s, "pool-openrouter-free", new Headers({ "x-ratelimit-remaining-requests": "abc" }), NOW), 0);
  // Reset within the rolling per-minute window: the figure belongs to that window, which takes no correction.
  const r = seeded();
  assert.equal(recordRateLimitHeaders(r, "pool-openrouter-free", new Headers({ "x-ratelimit-remaining-requests": "3", "x-ratelimit-reset-requests": "20s" }), NOW), 0);
  assert.equal(corrections(r).length, 0);
  // Throttle: one recording per pool per 5 minutes.
  const t = seeded();
  addPool(t, "pool-groq", "groq", [{ name: "daily", unit: "requests", anchor: "fixed" }]);
  const h = new Headers({ "x-ratelimit-remaining-requests": "9", "x-ratelimit-reset-requests": "1h" });
  assert.equal(recordRateLimitHeaders(t, "pool-groq", h, NOW), 1);
  assert.equal(recordRateLimitHeaders(t, "pool-groq", h, "2026-12-20T12:01:00.000Z"), 0);
  assert.equal(corrections(t).length, 1);
});

test("recordLimitReset fills the single fixed window until the parsed reset", () => {
  const s = seeded();
  assert.equal(recordLimitReset(s, "pool-openrouter-free", "2026-12-20T18:00:00.000Z", NOW), 1);
  const rows = corrections(s);
  assert.equal(rows[0].source, "limit-error");
  assert.equal(rows[0].remaining, 0);
  assert.equal(windowUsed(s, "openrouter", "daily"), 50);
  // A reset inside the per-minute rolling window is that window's, so the daily window is left alone.
  const r = seeded();
  assert.equal(recordLimitReset(r, "pool-openrouter-free", "2026-12-20T12:00:30.000Z", NOW), 0);
  assert.equal(recordLimitReset(r, "pool-openrouter-free", undefined, NOW), 0);
  assert.equal(recordLimitReset(r, "pool-openrouter-free", "not a time", NOW), 0);
  assert.equal(corrections(r).length, 0);
});

test("recordLimitError lowers estimated limits once, then sets the reset", () => {
  const s = seeded();
  addPool(s, "pool-est", "est", [{ name: "day", unit: "requests", anchor: "rolling", lengthMs: 86_400_000, limit: 100 }]);
  for (let i = 0; i < 5; i++) {
    s.recordUsage({ idemKey: `u${i}`, at: NOW, provider: "est", model: "m", stepKind: "chat", source: "faraday", requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 });
  }
  const at = "2026-12-20T12:00:01.000Z";
  assert.equal(recordLimitError(s, { provider: "est", model: "m", at, idemKey: "lim1" }), "recorded");
  assert.equal(recordLimitError(s, { provider: "est", model: "m", at, idemKey: "lim1" }), "duplicate");
  const limit = s.db.prepare("SELECT limit_value FROM pool_window WHERE id = 'pool-est:day'").get() as { limit_value: number };
  assert.equal(limit.limit_value, 6);
});

test("recordGatewayUsage records token counts once per idempotency key", () => {
  const s = seeded();
  addPool(s, "pool-tok", "tok", [{ name: "tokens", unit: "tokens_in", anchor: "rolling", lengthMs: 86_400_000, limit: 10_000 }]);
  const usage = { provider: "tok", model: "m", tokensIn: 120, tokensOut: 30, at: NOW };
  assert.equal(recordGatewayUsage(s, "pool-tok", usage, "resp-1"), "recorded");
  assert.equal(recordGatewayUsage(s, "pool-tok", usage, "resp-1"), "duplicate");
  assert.equal(windowUsed(s, "tok", "tokens"), 120);
  assert.equal(recordGatewayUsage(s, "pool-openrouter-free", usage, "resp-2"), "skipped");
  assert.equal(recordGatewayUsage(s, "pool-tok", { ...usage, tokensIn: Number.NaN }, "resp-3"), "skipped");
});

test("handleProviderCall: success records usage, 429 learns the limit, 401 changes nothing", () => {
  const s = seeded();
  const base = { providerId: "openrouter", model: "m", headers: new Headers() };
  handleProviderCall(s, { ...base, status: 200, responseId: "gen-1", tokensIn: 10, tokensOut: 2 }, { now: NOW });
  handleProviderCall(s, { ...base, status: 200, responseId: "gen-1", tokensIn: 10, tokensOut: 2 }, { now: NOW });
  assert.equal(windowUsed(s, "openrouter", "per minute"), 1);
  handleProviderCall(s, { ...base, status: 401, errorText: "HTTP 401" }, { now: NOW });
  assert.equal(corrections(s).length, 0);
  handleProviderCall(s, { ...base, status: 429, headers: new Headers({ "retry-after": "21600" }), errorText: "HTTP 429" }, { now: NOW });
  const rows = corrections(s);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].reset_at, "2026-12-20T18:00:00.000Z");
  const events = s.db.prepare("SELECT source FROM usage_event ORDER BY id").all() as Array<{ source: string }>;
  assert.deepEqual(events.map((e) => e.source), ["faraday", "limit-error"]);
});

test("handleProviderCall never throws and starts the openrouter probe only after a success", () => {
  const s = seeded();
  let probes = 0;
  const ctx = { now: NOW, usageKind: "openrouter-key" as const, probe: () => { probes += 1; return Promise.reject(new Error(KEY)); } };
  handleProviderCall(s, { providerId: "openrouter", model: "m", status: 500, headers: new Headers(), errorText: "HTTP 500" }, ctx);
  assert.equal(probes, 0);
  handleProviderCall(s, { providerId: "openrouter", model: "m", status: 200, headers: new Headers(), tokensIn: 1, tokensOut: 1 }, ctx);
  assert.equal(probes, 1);
  s.db.close();
  assert.doesNotThrow(() => handleProviderCall(s, { providerId: "openrouter", model: "m", status: 429, headers: new Headers() }, { now: NOW }));
  assert.doesNotThrow(() => handleProviderCall(s, { providerId: "openrouter", model: "m", status: 200, headers: new Headers() }, { now: "garbage" }));
});

test("after a limit error cuts the day short, a later probe opens the rest of the day and the daily window stays visible", async () => {
  const s = seeded();
  const daily = (n: number) => fakeFetch(() => keyBody({ free_model_daily_requests: { used: 50 - n, limit: 50, remaining: n } }));
  assert.equal(await probeOpenRouterKey(daily(40).fetch, KEY, NOW, s, "pool-openrouter-free"), 1);
  handleProviderCall(s, { providerId: "openrouter", model: "m", status: 429, headers: new Headers({ "retry-after": "3600" }) },
    { now: "2026-12-20T12:10:00.000Z" });
  // Full until the reset (the ledger's own lowering also moved the estimated limit down first).
  const full = s.windowsFor("openrouter", "m", "2026-12-20T12:20:00.000Z")[0].windows.find((w) => w.name === "daily");
  assert.ok(full);
  assert.equal(full.used, full.limit);
  const later = "2026-12-20T13:30:00.000Z";
  assert.equal(await probeOpenRouterKey(daily(30).fetch, KEY, later, s, "pool-openrouter-free"), 1);
  assert.equal(corrections(s).length, 3);
  assert.notEqual(windowUsed(s, "openrouter", "daily", later), undefined, "the daily window is still read");
});

test("recordLimitReset marks all fixed windows full on a multi-window pool like sambanova", () => {
  const s = seeded();
  const resetAt = "2026-12-20T18:00:00.000Z";
  assert.equal(recordLimitReset(s, "pool-sambanova-free", resetAt, NOW), 2);
  const pool = s.windowsFor("sambanova", "*", NOW).find((p) => p.poolId === "pool-sambanova-free");
  assert.ok(pool && pool.windows.length === 2);
  for (const w of pool.windows) {
    assert.equal(w.used, w.limit);
  }
});

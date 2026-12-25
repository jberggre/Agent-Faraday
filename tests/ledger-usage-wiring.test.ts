// The daemon's usage wiring: off without a ledger flag, and with one it feeds a temp-folder ledger.
// A fake service object stands in for FaradayService; no real data folder, network or key is used.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import type { FaradayService } from "@faraday/kernel";
import { attachUsageLearning, detachUsageLearning } from "../apps/daemon/src/usageWiring.ts";
import type { GatewayDeps } from "../packages/kernel/src/models.ts";

const KEY = "sk-or-v1-WIRINGSECRET-42";
const NOW = "2026-12-20T12:00:00.000Z";

function fakeService(dataDir: string): { service: FaradayService; deps: Partial<GatewayDeps> } {
  const deps: Partial<GatewayDeps> = { keyFor: () => KEY };
  const service = {
    dataDir,
    gateway: { deps },
    config: { config: { models: { providers: [{ id: "openrouter", baseUrl: "https://openrouter.ai/api/v1", secretId: "s", apiKeyEnv: "OPENROUTER_API_KEY", model: "m" }] } } },
  } as unknown as FaradayService;
  return { service, deps };
}

function withFlags(t: { after: (fn: () => void) => void }, shadow?: string, plans?: string): void {
  const before = { s: process.env.FARADAY_SHADOW_ROUTER, p: process.env.FARADAY_PLANS };
  if (shadow === undefined) delete process.env.FARADAY_SHADOW_ROUTER; else process.env.FARADAY_SHADOW_ROUTER = shadow;
  if (plans === undefined) delete process.env.FARADAY_PLANS; else process.env.FARADAY_PLANS = plans;
  t.after(() => {
    if (before.s === undefined) delete process.env.FARADAY_SHADOW_ROUTER; else process.env.FARADAY_SHADOW_ROUTER = before.s;
    if (before.p === undefined) delete process.env.FARADAY_PLANS; else process.env.FARADAY_PLANS = before.p;
  });
}

test("with neither flag the gateway gets no observer", (t) => {
  withFlags(t);
  const dir = mkdtempSync(join(tmpdir(), "faraday-usage-wiring-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const { service, deps } = fakeService(dir);
  assert.equal(attachUsageLearning(service), false);
  assert.equal(deps.onProviderCall, undefined);
});

test("FARADAY_PLANS=1 sets the observer; a 429 and a success land in the temp ledger and the probe never leaks the key", async (t) => {
  withFlags(t, undefined, "1");
  const dir = mkdtempSync(join(tmpdir(), "faraday-usage-wiring-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const { service, deps } = fakeService(dir);
  const logs: string[] = [];
  const calls: string[] = [];
  const fakeFetch = (async (url: string | URL | Request) => {
    calls.push(String(url));
    throw new Error(`refused for ${KEY}`);
  }) as typeof fetch;
  assert.equal(attachUsageLearning(service, { fetch: fakeFetch, now: () => NOW, log: (m) => logs.push(m) }), true);
  assert.equal(typeof deps.onProviderCall, "function");
  deps.onProviderCall!({ providerId: "openrouter", model: "m", status: 429, headers: new Headers({ "retry-after": "3600" }) });
  deps.onProviderCall!({ providerId: "openrouter", model: "m", status: 200, headers: new Headers(), responseId: "gen-9", tokensIn: 5, tokensOut: 1 });
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.deepEqual(calls, ["https://openrouter.ai/api/v1/key"]);
  detachUsageLearning(service);
  assert.equal(deps.onProviderCall, undefined);

  const db = new DatabaseSync(join(dir, "ledger.db"));
  const events = db.prepare("SELECT source FROM usage_event ORDER BY id").all() as Array<{ source: string }>;
  assert.deepEqual(events.map((e) => e.source), ["limit-error", "faraday"]);
  const corr = db.prepare("SELECT source, reset_at FROM usage_correction").all() as Array<Record<string, unknown>>;
  assert.deepEqual(corr.map((c) => ({ ...c })), [{ source: "limit-error", reset_at: "2026-12-20T13:00:00.000Z" }]);
  const tables = db.prepare("SELECT name FROM sqlite_master WHERE type = 'table'").all() as Array<{ name: string }>;
  const dump = tables.map((r) => JSON.stringify(db.prepare(`SELECT * FROM "${r.name}"`).all())).join("\n");
  db.close();
  assert.ok(!dump.includes(KEY));
  for (const line of logs) assert.ok(!line.includes(KEY), line);
});

test("the key probe runs only when the openrouter provider points at openrouter.ai itself", async (t) => {
  withFlags(t, "1");
  const dir = mkdtempSync(join(tmpdir(), "faraday-usage-wiring-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const { service, deps } = fakeService(dir);
  (service.config.config.models.providers[0] as { baseUrl: string }).baseUrl = "https://proxy.example.invalid/api/v1";
  const calls: string[] = [];
  const fakeFetch = (async (url: string | URL | Request) => {
    calls.push(String(url));
    return new Response("{}", { status: 200 });
  }) as typeof fetch;
  attachUsageLearning(service, { fetch: fakeFetch, now: () => NOW, log: () => undefined });
  deps.onProviderCall!({ providerId: "openrouter", model: "m", status: 200, headers: new Headers(), tokensIn: 1, tokensOut: 1 });
  await new Promise((resolve) => setTimeout(resolve, 20));
  detachUsageLearning(service);
  assert.deepEqual(calls, []);
});

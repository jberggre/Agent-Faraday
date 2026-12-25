// Ledger route GET /api/ledger/pools: a fresh temp data folder is seeded, a folder with usage shows the
// remaining share and reset time, a broken ledger file gives an empty list (never a 500 or a path), and the
// HTTP route sits behind the token. Every clock value is pinned by passing `now`.
import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { createFaradayServer, type FaradayServer } from "../apps/daemon/src/server.ts";
import { routeLedger } from "../apps/daemon/src/ledgerRoutes.ts";
import { migrateLedger } from "../packages/kernel/src/ledger/schema.ts";
import { seedRoutingConfig } from "../packages/kernel/src/ledger/seed.ts";
import { LedgerStore } from "../packages/kernel/src/ledger/ledgerStore.ts";
import { loadRoutingConfig, proposeFitUpdate } from "../packages/kernel/src/ledger/routingConfig.ts";
import { tempDir } from "./helpers.ts";

const NOW = "2026-12-20T14:00:00.000Z";
const TOKEN = "ledger-route-token";

type PoolView = {
  id: string;
  label: string;
  kind: string;
  lastEventAt: string | null;
  windows: Array<{ name: string; remainingFraction: number; resetAt: string | null; limitSource: string }>;
};

function bodyPools(body: Record<string, unknown>): PoolView[] {
  return body.pools as PoolView[];
}

test("a fresh data folder gets the seeded ledger, and the rolling window shows full", () => {
  const tmp = tempDir();
  try {
    const out = routeLedger({ dataDir: tmp.dir, hasKey: () => true }, "GET", "/api/ledger/pools", NOW);
    assert.ok(out);
    assert.equal(out.status, 200);
    assert.equal(out.body.ok, true);
    assert.ok(existsSync(join(tmp.dir, "ledger.db")), "the ledger file is created on first read");
    const pools = bodyPools(out.body);
    const openrouter = pools.find((p) => p.id === "pool-openrouter-free");
    assert.ok(openrouter, "seeded OpenRouter pool is listed");
    assert.equal(openrouter.label, "OpenRouter free models");
    assert.equal(openrouter.kind, "free");
    assert.equal(openrouter.lastEventAt, null);
    assert.deepEqual(openrouter.windows.find((w) => w.name === "per minute"), {
      name: "per minute",
      remainingFraction: null,
      basis: "none",
      limit: 20,
      unit: "requests",
      resetAt: null,
      limitSource: "estimated",
    });
    const agy = pools.find((p) => p.id === "pool-agy-free");
    assert.deepEqual(agy?.windows, []);
  } finally {
    tmp.cleanup();
  }
});

test("usage shows the remaining share, the reset time and the last event", () => {
  const tmp = tempDir();
  try {
    const file = join(tmp.dir, "ledger.db");
    const db = new DatabaseSync(file);
    migrateLedger(db);
    seedRoutingConfig(db, NOW);
    const store = new LedgerStore(db);
    store.openWindowInstance("pool-gemini-cli:daily", "2026-12-20T00:00:00.000Z", "2026-12-21T08:00:00.000Z");
    store.recordUsage({
      idemKey: "route-e1",
      at: "2026-12-20T13:00:00.000Z",
      provider: "gemini",
      model: "gemini-test",
      stepKind: "research",
      source: "faraday",
      requests: 10,
      tokensIn: 0,
      tokensOut: 0,
      usd: 0,
    });
    db.close();

    const out = routeLedger({ dataDir: tmp.dir, helperState: () => "connected" }, "GET", "/api/ledger/pools", NOW);
    assert.ok(out);
    const gemini = bodyPools(out.body).find((p) => p.id === "pool-gemini-cli");
    assert.ok(gemini);
    assert.equal(gemini.lastEventAt, "2026-12-20T13:00:00.000Z");
    assert.deepEqual(gemini.windows, [{
      name: "daily",
      remainingFraction: 0.99,
      basis: "counted",
      limit: 1000,
      unit: "requests",
      resetAt: "2026-12-21T08:00:00.000Z",
      limitSource: "published",
    }]);
  } finally {
    tmp.cleanup();
  }
});

test("a broken ledger file gives a safe structured error, and the body names no path", () => {
  const tmp = tempDir();
  try {
    writeFileSync(join(tmp.dir, "ledger.db"), "this is not a database");
    const out = routeLedger({ dataDir: tmp.dir }, "GET", "/api/ledger/pools", NOW);
    assert.ok(out);
    assert.equal(out.status, 500);
    assert.deepEqual(out.body, { ok: false, error: "Could not read usage ledger.", pools: [] });
    assert.ok(!JSON.stringify(out.body).includes(tmp.dir));
  } finally {
    tmp.cleanup();
  }
});

test("only GET /api/ledger/pools is answered by the route module", () => {
  const tmp = tempDir();
  try {
    assert.equal(routeLedger({ dataDir: tmp.dir }, "POST", "/api/ledger/pools", NOW), null);
    assert.equal(routeLedger({ dataDir: tmp.dir }, "GET", "/api/ledger/other", NOW), null);
    assert.equal(existsSync(join(tmp.dir, "ledger.db")), false, "an unanswered path never opens the ledger");
  } finally {
    tmp.cleanup();
  }
});

test("GET /api/ledger/pools over HTTP needs the token and returns no paths", async (t) => {
  const tmp = tempDir();
  const webDist = join(tmp.dir, "web");
  mkdirSync(webDist, { recursive: true });
  const running: FaradayServer = await createFaradayServer({
    dataDir: join(tmp.dir, "data"),
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: TOKEN,
    webDist,
  });
  t.after(async () => {
    const closed = running.close();
    running.server.closeAllConnections?.();
    await closed;
    tmp.cleanup();
  });
  const url = `${running.url.replace(/\/$/, "")}/api/ledger/pools`;

  const denied = await fetch(url);
  assert.equal(denied.status, 401);

  const res = await fetch(url, { headers: { authorization: `Bearer ${TOKEN}` } });
  assert.equal(res.status, 200);
  const text = await res.text();
  const json = JSON.parse(text) as Record<string, unknown>;
  assert.equal(json.ok, true);
  assert.ok(Array.isArray(json.pools));
  assert.ok(!text.includes(tmp.dir), "the response names no folder path");
});

test("GET /api/ledger/fit-updates lists pending updates and POST .../apply applies one", () => {
  const tmp = tempDir();
  try {
    const empty = routeLedger({ dataDir: tmp.dir }, "GET", "/api/ledger/fit-updates", NOW);
    assert.ok(empty);
    assert.equal(empty.status, 200);
    assert.deepEqual(empty.body, { ok: true, updates: [] });

    const db = new DatabaseSync(join(tmp.dir, "ledger.db"));
    const id = proposeFitUpdate(
      db,
      { stepKind: "research", providerId: "openrouter", value: 0.72, source: "measured", reason: "Strong recent runs" },
      NOW,
    );
    db.close();

    const pending = routeLedger({ dataDir: tmp.dir }, "GET", "/api/ledger/fit-updates", NOW);
    assert.ok(pending);
    assert.equal(pending.status, 200);
    assert.equal(pending.body.ok, true);
    const updates = (pending.body as { updates: Array<{ id: string; stepKind: string; providerId: string; newValue: number; source: string; reason: string; proposedAt: string }> }).updates;
    assert.equal(updates.length, 1);
    assert.equal(updates[0]!.id, id);
    assert.equal(updates[0]!.stepKind, "research");
    assert.equal(updates[0]!.providerId, "openrouter");
    assert.equal(updates[0]!.newValue, 0.72);
    assert.equal(updates[0]!.reason, "Strong recent runs");

    const applied = routeLedger({ dataDir: tmp.dir }, "POST", `/api/ledger/fit-updates/${id}/apply`, NOW);
    assert.ok(applied);
    assert.equal(applied.status, 200);
    assert.deepEqual(applied.body, { ok: true, applied: id });

    const after = routeLedger({ dataDir: tmp.dir }, "GET", "/api/ledger/fit-updates", NOW);
    assert.ok(after);
    assert.deepEqual(after.body, { ok: true, updates: [] });

    const checkDb = new DatabaseSync(join(tmp.dir, "ledger.db"));
    const cfg = loadRoutingConfig(checkDb);
    assert.equal(cfg.fit("research", "openrouter"), 0.72);
    checkDb.close();

    const again = routeLedger({ dataDir: tmp.dir }, "POST", `/api/ledger/fit-updates/${id}/apply`, NOW);
    assert.ok(again);
    assert.equal(again.status, 409);

    const missing = routeLedger({ dataDir: tmp.dir }, "POST", "/api/ledger/fit-updates/does-not-exist/apply", NOW);
    assert.ok(missing);
    assert.equal(missing.status, 404);
  } finally {
    tmp.cleanup();
  }
});

test("POST /api/ledger/fit-updates/:id/dismiss marks a pending update rejected", () => {
  const tmp = tempDir();
  try {
    const db = new DatabaseSync(join(tmp.dir, "ledger.db"));
    migrateLedger(db);
    seedRoutingConfig(db, NOW);
    const id = proposeFitUpdate(
      db,
      { stepKind: "research", providerId: "openrouter", value: 0.65, source: "measured", reason: "Noisy test" },
      NOW,
    );
    db.close();

    const dismissed = routeLedger({ dataDir: tmp.dir }, "POST", `/api/ledger/fit-updates/${id}/dismiss`, NOW);
    assert.ok(dismissed);
    assert.equal(dismissed.status, 200);
    assert.deepEqual(dismissed.body, { ok: true, dismissed: id });

    const after = routeLedger({ dataDir: tmp.dir }, "GET", "/api/ledger/fit-updates", NOW);
    assert.ok(after);
    assert.deepEqual(after.body, { ok: true, updates: [] });

    const checkDb = new DatabaseSync(join(tmp.dir, "ledger.db"));
    const row = checkDb.prepare("SELECT status FROM fit_update WHERE id = ?").get(id) as { status: string };
    assert.equal(row.status, "rejected");
    checkDb.close();

    const again = routeLedger({ dataDir: tmp.dir }, "POST", `/api/ledger/fit-updates/${id}/dismiss`, NOW);
    assert.ok(again);
    assert.equal(again.status, 409);

    const missing = routeLedger({ dataDir: tmp.dir }, "POST", "/api/ledger/fit-updates/does-not-exist/dismiss", NOW);
    assert.ok(missing);
    assert.equal(missing.status, 404);
  } finally {
    tmp.cleanup();
  }
});

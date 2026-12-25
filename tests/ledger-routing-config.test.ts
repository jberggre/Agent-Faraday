import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { STEP_KINDS } from "@faraday/protocol";
import { migrateLedger } from "../packages/kernel/src/ledger/schema.ts";
import { DEFAULT_SCORE_CONFIG, type WindowState } from "../packages/kernel/src/ledger/score.ts";
import {
  applyFitUpdate,
  DEFAULT_FIT_FLOOR,
  loadRoutingConfig,
  proposeFitUpdate,
} from "../packages/kernel/src/ledger/routingConfig.ts";
import { seedRoutingConfig, SEED_PROVIDER_IDS } from "../packages/kernel/src/ledger/seed.ts";
import { route, type Candidate } from "../packages/kernel/src/ledger/route.ts";

const NOW = "2026-12-20T14:00:00.000Z";

function freshDb(): DatabaseSync {
  const db = new DatabaseSync(":memory:");
  migrateLedger(db);
  seedRoutingConfig(db, NOW);
  return db;
}

function snapshot(db: DatabaseSync): string {
  const config = db.prepare("SELECT key, value, version FROM routing_config ORDER BY key").all();
  const updates = db.prepare("SELECT id, status FROM fit_update ORDER BY id").all();
  return JSON.stringify({ config, updates });
}

test("seeded defaults match DEFAULT_SCORE_CONFIG and version is 1", () => {
  const db = freshDb();
  const cfg = loadRoutingConfig(db);
  assert.deepEqual(cfg.score, DEFAULT_SCORE_CONFIG);
  for (const kind of STEP_KINDS) {
    assert.equal(cfg.floor(kind), DEFAULT_FIT_FLOOR);
  }
  assert.equal(cfg.version, 1);
  db.close();
});

test("an unknown provider has fit 0", () => {
  const db = freshDb();
  const cfg = loadRoutingConfig(db);
  assert.equal(cfg.fit("build", "no-such-provider"), 0);
  db.close();
});

test("proposeFitUpdate writes a pending row and does not change fit()", () => {
  const db = freshDb();
  const cfg = loadRoutingConfig(db);
  const before = cfg.fit("research", "gemini");
  const id = proposeFitUpdate(
    db,
    { stepKind: "research", providerId: "gemini", value: 0.9, source: "measured", reason: "eval" },
    NOW,
  );
  const row = db.prepare("SELECT status FROM fit_update WHERE id = ?").get(id) as { status: string };
  assert.equal(row.status, "pending");
  assert.equal(cfg.fit("research", "gemini"), before);
  assert.equal(loadRoutingConfig(db).version, 1);
  db.close();
});

test("applyFitUpdate changes fit() and bumps the version", () => {
  const db = freshDb();
  const cfg = loadRoutingConfig(db);
  const id = proposeFitUpdate(
    db,
    { stepKind: "research", providerId: "gemini", value: 0.9, source: "measured", reason: "eval" },
    NOW,
  );
  applyFitUpdate(db, id, NOW);
  assert.equal(cfg.fit("research", "gemini"), 0.9);
  assert.equal(cfg.version, 2);
  db.close();
});

test("applying a non-existent id throws and changes nothing", () => {
  const db = freshDb();
  const before = snapshot(db);
  assert.throws(() => applyFitUpdate(db, "missing-id", NOW));
  assert.equal(snapshot(db), before);
  db.close();
});

test("applying an already-applied id throws and changes nothing", () => {
  const db = freshDb();
  const id = proposeFitUpdate(
    db,
    { stepKind: "build", providerId: "claude", value: 0.7, source: "owner-order", reason: "order" },
    NOW,
  );
  applyFitUpdate(db, id, NOW);
  const before = snapshot(db);
  assert.throws(() => applyFitUpdate(db, id, NOW));
  assert.equal(snapshot(db), before);
  db.close();
});

test("seeding twice is idempotent and keeps applied changes", () => {
  const db = freshDb();
  const id = proposeFitUpdate(
    db,
    { stepKind: "build", providerId: "claude", value: 0.7, source: "owner-order", reason: "order" },
    NOW,
  );
  applyFitUpdate(db, id, NOW);
  const before = snapshot(db);
  seedRoutingConfig(db, NOW);
  assert.equal(snapshot(db), before);
  assert.equal(loadRoutingConfig(db).fit("build", "claude"), 0.7);
  db.close();
});

test("every seeded fit carries a source, and every seeded window a limit_source", () => {
  const db = freshDb();
  const fits = db.prepare("SELECT key, value FROM routing_config WHERE key LIKE 'fit.%'").all() as Array<{
    key: string;
    value: string;
  }>;
  assert.equal(fits.length, STEP_KINDS.length * SEED_PROVIDER_IDS.length);
  for (const f of fits) {
    const parsed = JSON.parse(f.value) as { fit: number; source: string };
    assert.ok(["measured", "owner-order"].includes(parsed.source), f.key);
  }
  const windows = db.prepare("SELECT name, limit_source FROM pool_window").all() as Array<{
    name: string;
    limit_source: string;
  }>;
  assert.ok(windows.length > 0);
  for (const w of windows) assert.ok(["published", "estimated", "manual"].includes(w.limit_source), w.name);
  db.close();
});

test("loaded config satisfies route() and routes a step", () => {
  const db = freshDb();
  const cfg = loadRoutingConfig(db);
  const daily: WindowState = {
    name: "daily",
    limit: 1000,
    used: 0,
    anchor: { kind: "session", lengthMs: 86_400_000, startedAt: "2026-12-20T00:00:00.000Z" },
    ownerReserve: 0,
  };
  const candidates: Candidate[] = [
    {
      providerId: "gemini",
      model: "*",
      automatable: true,
      pools: [{ kind: "free", windows: [daily] }],
    },
    { providerId: "freebuff", model: "*", automatable: false, pools: [{ kind: "free", windows: [] }] },
  ];
  const result = route(
    { kind: "research", private: false, estUnits: { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 }, estDurationMs: 60_000 },
    candidates,
    cfg,
    NOW,
  );
  assert.equal(result.choice, "gemini");
  db.close();
});

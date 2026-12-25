import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { LEDGER_VERSION, migrateLedger } from "../packages/kernel/src/ledger/schema.ts";
import { seedRoutingConfig } from "../packages/kernel/src/ledger/seed.ts";
import { applyFitUpdate, loadRoutingConfig, proposeFitUpdate } from "../packages/kernel/src/ledger/routingConfig.ts";
import {
  MIN_OUTCOMES,
  MAX_FIT_STEP,
  outcomeCounts,
  proposeFromOutcome,
  type Outcome,
} from "../packages/kernel/src/planner/outcomes.ts";

const NOW = "2026-12-20T15:00:00.000Z";

function freshDb(): DatabaseSync {
  const db = new DatabaseSync(":memory:");
  migrateLedger(db);
  seedRoutingConfig(db, NOW);
  return db;
}

function pending(db: DatabaseSync): Array<{ id: string; new_value: number; source: string; reason: string }> {
  return db
    .prepare("SELECT id, new_value, source, reason FROM fit_update WHERE status = 'pending' ORDER BY proposed_at, id")
    .all() as Array<{ id: string; new_value: number; source: string; reason: string }>;
}

const pass: Outcome = { kind: "build", provider: "claude", verifyPassed: true, ownerRating: null };
const fail: Outcome = { kind: "build", provider: "claude", verifyPassed: false, ownerRating: null };

function setFit(db: DatabaseSync, value: number): void {
  const id = proposeFitUpdate(
    db,
    { stepKind: "build", providerId: "claude", value, source: "owner-order", reason: "test setup" },
    NOW,
  );
  applyFitUpdate(db, id, NOW);
}

test("the outcome counter arrives by ledger version 6", () => {
  const db = freshDb();
  assert.equal(LEDGER_VERSION, 6);
  const row = db.prepare("SELECT version FROM ledger_meta LIMIT 1").get() as { version: number };
  assert.equal(row.version, 6);
  migrateLedger(db);
  const again = db.prepare("SELECT version FROM ledger_meta LIMIT 1").get() as { version: number };
  assert.equal(again.version, 6);
  db.close();
});

test("the thresholds match the plan", () => {
  assert.equal(MIN_OUTCOMES, 5);
  assert.equal(MAX_FIT_STEP, 0.05);
});

test("fewer than 5 outcomes proposes nothing", () => {
  const db = freshDb();
  for (let i = 0; i < 4; i++) assert.equal(proposeFromOutcome(db, pass, NOW), null);
  assert.deepEqual(pending(db), []);
  assert.deepEqual(outcomeCounts(db, "build", "claude"), { good: 4, bad: 0 });
  db.close();
});

test("5 passes propose +0.05 as a measured change and reset the counter", () => {
  const db = freshDb();
  let id: string | null = null;
  for (let i = 0; i < 5; i++) id = proposeFromOutcome(db, pass, NOW);
  assert.ok(id);
  const rows = pending(db);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].id, id);
  assert.equal(rows[0].new_value, 0.55);
  assert.equal(rows[0].source, "measured");
  assert.match(rows[0].reason, /5 good, 0 bad/);
  assert.deepEqual(outcomeCounts(db, "build", "claude"), { good: 0, bad: 0 });
  db.close();
});

test("nothing changes fit() until applyFitUpdate", () => {
  const db = freshDb();
  const cfg = loadRoutingConfig(db);
  let id: string | null = null;
  for (let i = 0; i < 5; i++) id = proposeFromOutcome(db, pass, NOW);
  assert.equal(cfg.fit("build", "claude"), 0.5);
  assert.ok(id);
  applyFitUpdate(db, id, NOW);
  assert.equal(cfg.fit("build", "claude"), 0.55);
  db.close();
});

test("5 passes near the top are capped at 1.0", () => {
  const db = freshDb();
  setFit(db, 0.98);
  for (let i = 0; i < 5; i++) proposeFromOutcome(db, pass, NOW);
  const rows = pending(db);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].new_value, 1);
  db.close();
});

test("5 passes at 1.0 propose nothing, since the fit cannot move", () => {
  const db = freshDb();
  setFit(db, 1);
  for (let i = 0; i < 5; i++) assert.equal(proposeFromOutcome(db, pass, NOW), null);
  assert.deepEqual(pending(db), []);
  assert.deepEqual(outcomeCounts(db, "build", "claude"), { good: 0, bad: 0 });
  db.close();
});

test("5 failures near the bottom are floored at 0", () => {
  const db = freshDb();
  setFit(db, 0.02);
  for (let i = 0; i < 5; i++) proposeFromOutcome(db, fail, NOW);
  const rows = pending(db);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].new_value, 0);
  db.close();
});

test("a mixed batch moves by less than the full step", () => {
  const db = freshDb();
  for (const o of [pass, pass, pass, fail, pass]) proposeFromOutcome(db, o, NOW);
  const rows = pending(db);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].new_value, 0.53);
  assert.ok(Math.abs(rows[0].new_value - 0.5) <= MAX_FIT_STEP);
  db.close();
});

test("the owner's rating outranks the verify result", () => {
  const db = freshDb();
  proposeFromOutcome(db, { kind: "build", provider: "claude", verifyPassed: true, ownerRating: "bad" }, NOW);
  proposeFromOutcome(db, { kind: "build", provider: "claude", verifyPassed: false, ownerRating: "good" }, NOW);
  assert.deepEqual(outcomeCounts(db, "build", "claude"), { good: 1, bad: 1 });
  db.close();
});

test("an outcome with no verify result and no rating is not counted", () => {
  const db = freshDb();
  const empty: Outcome = { kind: "build", provider: "claude", verifyPassed: null, ownerRating: null };
  for (let i = 0; i < 6; i++) assert.equal(proposeFromOutcome(db, empty, NOW), null);
  assert.deepEqual(outcomeCounts(db, "build", "claude"), { good: 0, bad: 0 });
  assert.deepEqual(pending(db), []);
  db.close();
});

test("counts are kept per kind and provider", () => {
  const db = freshDb();
  for (let i = 0; i < 4; i++) proposeFromOutcome(db, pass, NOW);
  proposeFromOutcome(db, { ...pass, provider: "agy" }, NOW);
  proposeFromOutcome(db, { ...pass, kind: "review" }, NOW);
  assert.deepEqual(pending(db), []);
  assert.deepEqual(outcomeCounts(db, "build", "agy"), { good: 1, bad: 0 });
  assert.deepEqual(outcomeCounts(db, "review", "claude"), { good: 1, bad: 0 });
  db.close();
});

test("an unknown step kind is refused and counts nothing", () => {
  const db = freshDb();
  const bad = { ...pass, kind: "dance" } as unknown as Outcome;
  assert.throws(() => proposeFromOutcome(db, bad, NOW), RangeError);
  const rows = db.prepare("SELECT COUNT(*) AS n FROM fit_outcome").get() as { n: number };
  assert.equal(rows.n, 0);
  db.close();
});

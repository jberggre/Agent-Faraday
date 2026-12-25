import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { LedgerStore, type UsageEvent } from "../packages/kernel/src/ledger/ledgerStore.ts";
import { openLedger } from "../packages/kernel/src/ledger/openLedger.ts";
import { migrateLedger } from "../packages/kernel/src/ledger/schema.ts";

const NOW = "2026-12-20T12:00:00.000Z";
const START = "2026-12-17T02:00:00.000Z";
const RESET = "2026-12-24T02:00:00.000Z";

interface WindowSpec {
  name: string;
  unit?: "requests" | "tokens_in" | "tokens_out" | "messages" | "usd";
  limit: number;
  source?: "published" | "estimated" | "manual";
  anchor?: "fixed" | "rolling" | "session";
  lengthMs?: number;
}

function addPool(db: DatabaseSync, id: string, members: Array<[string, string]>, ownerReserve = 0): void {
  db.prepare("INSERT INTO pool (id, label, kind, enabled, owner_reserve) VALUES (?, ?, 'subscription', 1, ?)")
    .run(id, id, ownerReserve);
  for (const [provider, model] of members) {
    db.prepare("INSERT INTO pool_member (pool_id, provider, model) VALUES (?, ?, ?)").run(id, provider, model);
  }
}

function addWindow(db: DatabaseSync, poolId: string, spec: WindowSpec): string {
  const id = `${poolId}:${spec.name}`;
  db.prepare(
    `INSERT INTO pool_window (id, pool_id, name, unit, limit_value, limit_source, anchor_kind, length_ms)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
  ).run(id, poolId, spec.name, spec.unit ?? "requests", spec.limit, spec.source ?? "published",
    spec.anchor ?? "fixed", spec.lengthMs ?? null);
  return id;
}

function event(idemKey: string, at: string, requests: number, extra: Partial<UsageEvent> = {}): UsageEvent {
  return {
    idemKey,
    at,
    provider: "gemini",
    model: "m1",
    stepKind: "build",
    source: "faraday",
    requests,
    tokensIn: 0,
    tokensOut: 0,
    usd: 0,
    ...extra,
  };
}

function usedOf(store: LedgerStore, poolId: string, at = NOW): number {
  const pool = store.windowsFor("gemini", "m1", at).find((p) => p.poolId === poolId);
  assert.ok(pool, `pool ${poolId} not matched`);
  assert.equal(pool.windows.length, 1);
  return pool.windows[0].used;
}

function freshStore(): { db: DatabaseSync; store: LedgerStore } {
  const db = new DatabaseSync(":memory:");
  const store = new LedgerStore(db);
  return { db, store };
}

test("a duplicate idemKey returns duplicate and counts once", () => {
  const { db, store } = freshStore();
  addPool(db, "p1", [["gemini", "m1"]]);
  const winId = addWindow(db, "p1", { name: "week", limit: 100 });
  store.openWindowInstance(winId, START, RESET);

  assert.equal(store.recordUsage(event("run-1:step-1", NOW, 7)), "recorded");
  assert.equal(store.recordUsage(event("run-1:step-1", NOW, 7)), "duplicate");
  assert.equal(usedOf(store, "p1"), 7);
  db.close();
});

test("one event against a model mapped to three pools lowers all three", () => {
  const { db, store } = freshStore();
  for (const id of ["pa", "pb", "pc"]) {
    addPool(db, id, [["gemini", "*"]]);
    const winId = addWindow(db, id, { name: "week", limit: 100 });
    store.openWindowInstance(winId, START, RESET);
  }
  store.recordUsage(event("e1", NOW, 10));
  assert.equal(usedOf(store, "pa"), 10);
  assert.equal(usedOf(store, "pb"), 10);
  assert.equal(usedOf(store, "pc"), 10);
  db.close();
});

test("Review focus 4: correction then one more event gives correction minus events since", () => {
  const { db, store } = freshStore();
  addPool(db, "p1", [["gemini", "m1"]]);
  const winId = addWindow(db, "p1", { name: "week", limit: 100 });
  const instance = store.openWindowInstance(winId, START, RESET);

  store.recordUsage(event("before-1", "2026-12-20T09:00:00.000Z", 50));
  store.addCorrection({ windowInstanceId: instance, at: "2026-12-20T10:00:00.000Z", remaining: 40, source: "probe" });
  store.recordUsage(event("after-1", "2026-12-20T11:00:00.000Z", 5));

  // remaining = 40 - 5 = 35, so used = 65. The drifted total (50 + 5 = 55 used) would give 45 left.
  assert.equal(usedOf(store, "p1"), 65);
  db.close();
});

test("a correction from a finished instance is ignored", () => {
  const { db, store } = freshStore();
  addPool(db, "p1", [["gemini", "m1"]]);
  const winId = addWindow(db, "p1", { name: "week", limit: 100 });
  const oldInstance = store.openWindowInstance(winId, "2026-12-10T02:00:00.000Z", START);
  store.openWindowInstance(winId, START, RESET);

  store.addCorrection({ windowInstanceId: oldInstance, at: "2026-12-16T10:00:00.000Z", remaining: 10, source: "manual" });
  // Writing against the finished instance is a no-op too.
  store.addCorrection({ windowInstanceId: oldInstance, at: NOW, remaining: 1, source: "manual" });
  assert.equal(usedOf(store, "p1"), 0);

  store.recordUsage(event("cur-1", "2026-12-20T11:00:00.000Z", 20));
  assert.equal(usedOf(store, "p1"), 20);
  db.close();
});

test("a reservation counts against headroom until released or expired", () => {
  const { db, store } = freshStore();
  addPool(db, "p1", [["gemini", "m1"]]);
  const winId = addWindow(db, "p1", { name: "week", limit: 100 });
  store.openWindowInstance(winId, START, RESET);

  store.reserve({ runId: "r1", stepId: "s1", poolId: "p1", units: zeroWith({ requests: 30 }), expiresAt: "2026-12-20T13:00:00.000Z" });
  assert.equal(usedOf(store, "p1"), 30);

  store.release("r1", "s1");
  assert.equal(usedOf(store, "p1"), 0);

  store.reserve({ runId: "r2", stepId: "s1", poolId: "p1", units: zeroWith({ requests: 30 }), expiresAt: "2026-12-20T13:00:00.000Z" });
  assert.equal(usedOf(store, "p1", "2026-12-20T13:30:00.000Z"), 0, "expired holds stop counting at once");
  assert.equal(store.expireReservations("2026-12-20T13:30:00.000Z"), 1);
  db.close();
});

test("release with an actual replaces the estimate", () => {
  const { db, store } = freshStore();
  addPool(db, "p1", [["gemini", "m1"]]);
  const winId = addWindow(db, "p1", { name: "week", limit: 100 });
  store.openWindowInstance(winId, START, RESET);

  store.reserve({ runId: "r1", stepId: "s1", poolId: "p1", units: zeroWith({ requests: 30 }), expiresAt: "2026-12-20T13:00:00.000Z" });
  store.release("r1", "s1", event("r1:s1", NOW, 12));
  assert.equal(usedOf(store, "p1"), 12);
  db.close();
});

test("Review focus 3: a restart between reserve and finish keeps the hold and does not double-count", () => {
  const dir = mkdtempSync(join(tmpdir(), "ledger-store-"));
  const file = join(dir, "ledger.db");
  try {
    const first = new DatabaseSync(file);
    const storeA = new LedgerStore(first);
    addPool(first, "p1", [["gemini", "m1"]]);
    const winId = addWindow(first, "p1", { name: "week", limit: 100 });
    storeA.openWindowInstance(winId, START, RESET);
    storeA.reserve({ runId: "r1", stepId: "s1", poolId: "p1", units: zeroWith({ requests: 30 }), expiresAt: "2026-12-20T13:00:00.000Z" });
    first.close();

    // Restart: the hold is still there.
    const second = new DatabaseSync(file);
    migrateLedger(second);
    const storeB = new LedgerStore(second);
    assert.equal(usedOf(storeB, "p1"), 30);

    // The step finishes and is recorded; the retry sends the same idempotency key.
    storeB.release("r1", "s1", event("r1:s1", NOW, 12));
    assert.equal(storeB.recordUsage(event("r1:s1", NOW, 12)), "duplicate");
    second.close();

    const third = new DatabaseSync(file);
    const storeC = new LedgerStore(third);
    assert.equal(usedOf(storeC, "p1"), 12, "counted once, hold gone");
    const left = third.prepare("SELECT COUNT(*) AS n FROM reservation").get() as { n: number };
    assert.equal(left.n, 0);
    third.close();
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("a limit error lowers only estimated limits that were under 100%", () => {
  const { db, store } = freshStore();
  addPool(db, "est", [["gemini", "m1"]]);
  addWindow(db, "est", { name: "week", limit: 100, source: "estimated" });
  store.openWindowInstance("est:week", START, RESET);
  addPool(db, "pub", [["gemini", "m1"]]);
  addWindow(db, "pub", { name: "week", limit: 100, source: "published" });
  store.openWindowInstance("pub:week", START, RESET);

  store.recordUsage(event("e1", "2026-12-20T10:00:00.000Z", 60));
  store.recordUsage(event("limit-1", "2026-12-20T11:00:00.000Z", 1, { source: "limit-error" }));

  const est = db.prepare("SELECT limit_value FROM pool_window WHERE id = ?").get("est:week") as { limit_value: number };
  const pub = db.prepare("SELECT limit_value FROM pool_window WHERE id = ?").get("pub:week") as { limit_value: number };
  assert.equal(est.limit_value, 61);
  assert.equal(pub.limit_value, 100);
  db.close();
});

test("a rolling window counts only events inside its length", () => {
  const { db, store } = freshStore();
  addPool(db, "p1", [["gemini", "m1"]]);
  addWindow(db, "p1", { name: "minute", limit: 100, anchor: "rolling", lengthMs: 60_000 });
  store.recordUsage(event("old", "2026-12-20T11:59:00.000Z", 9));
  store.recordUsage(event("new", "2026-12-20T11:59:30.000Z", 5));
  assert.equal(usedOf(store, "p1"), 5);
  db.close();
});

test("a fixed window with no open instance is left out", () => {
  const { db, store } = freshStore();
  addPool(db, "p1", [["gemini", "m1"]]);
  addWindow(db, "p1", { name: "week", limit: 100 });
  const pools = store.windowsFor("gemini", "m1", NOW);
  assert.equal(pools.length, 1);
  assert.deepEqual(pools[0].windows, []);
  db.close();
});

test("timestamps with different ISO spellings compare as the same instant", () => {
  const { db, store } = freshStore();
  addPool(db, "p1", [["gemini", "m1"]]);
  const winId = addWindow(db, "p1", { name: "week", limit: 100 });
  store.openWindowInstance(winId, START, RESET);
  store.recordUsage(event("e1", "2026-12-20T11:00:00Z", 4));
  assert.equal(usedOf(store, "p1", "2026-12-20T12:00:00+00:00"), 4);
  db.close();
});

function zeroWith(partial: { requests?: number; tokensIn?: number; tokensOut?: number; usd?: number }) {
  return { requests: 0, tokensIn: 0, tokensOut: 0, usd: 0, ...partial };
}

test("openLedger enables WAL mode and a 5000ms busy_timeout", () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-ledger-wal-"));
  try {
    const db = openLedger(dir, NOW);
    const mode = db.prepare("PRAGMA journal_mode").get() as { journal_mode: string };
    const timeout = db.prepare("PRAGMA busy_timeout").get() as { timeout: number };
    assert.equal(mode.journal_mode.toLowerCase(), "wal");
    assert.equal(timeout.timeout, 5000);
    db.close();
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("fixed calendar windows auto-open on read idempotently", () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-ledger-auto-"));
  try {
    const db = openLedger(dir, NOW);
    const store = new LedgerStore(db);
    const copilot = store.windowsFor("copilot", "*", NOW).find((p) => p.poolId === "pool-copilot-free");
    assert.ok(copilot && copilot.windows.length === 1);
    assert.equal(copilot.windows[0].anchor.kind, "fixed");
    const gemini = store.windowsFor("gemini", "*", NOW).find((p) => p.poolId === "pool-gemini-cli");
    assert.ok(gemini && gemini.windows.length === 1);
    assert.equal(gemini.windows[0].anchor.kind, "fixed");
    const sambanova = store.windowsFor("sambanova", "*", NOW).find((p) => p.poolId === "pool-sambanova-free");
    assert.ok(sambanova && sambanova.windows.length === 2);
    const countBefore = (db.prepare("SELECT COUNT(*) AS c FROM window_instance").get() as { c: number }).c;
    // Reading again is idempotent.
    store.windowsFor("sambanova", "*", NOW);
    const countAfter = (db.prepare("SELECT COUNT(*) AS c FROM window_instance").get() as { c: number }).c;
    assert.equal(countAfter, countBefore);
    db.close();
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

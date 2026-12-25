import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { migrateLedger } from "../packages/kernel/src/ledger/schema.ts";

function tableNames(db: DatabaseSync): string[] {
  const rows = db
    .prepare("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    .all() as Array<{ name: string }>;
  return rows.map((r) => r.name);
}

function schemaSql(db: DatabaseSync): string[] {
  const rows = db
    .prepare("SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name")
    .all() as Array<{ name: string; sql: string }>;
  return rows.map((r) => `${r.name}: ${r.sql}`);
}

function userVersion(db: DatabaseSync): number {
  const row = db.prepare("PRAGMA user_version").get() as { user_version: number };
  return row.user_version;
}

test("migrateLedger twice leaves the same table list", () => {
  const db = new DatabaseSync(":memory:");
  migrateLedger(db);
  const first = tableNames(db);
  migrateLedger(db);
  assert.deepEqual(tableNames(db), first);
  for (const name of [
    "ledger_meta",
    "pool",
    "pool_member",
    "pool_window",
    "window_instance",
    "usage_event",
    "usage_correction",
    "reservation",
    "routing_config",
  ]) {
    assert.ok(first.includes(name), `missing table ${name}`);
  }
  db.close();
});

test("a second usage_event with the same idem_key fails", () => {
  const db = new DatabaseSync(":memory:");
  migrateLedger(db);
  const insert = db.prepare(
    "INSERT INTO usage_event (idem_key, at, provider, model, step_kind, source, requests) VALUES (?, ?, ?, ?, ?, ?, ?)",
  );
  insert.run("run-1:step-1", "2026-12-20T10:00:00.000Z", "gemini", "m1", "build", "faraday", 1);
  assert.throws(() =>
    insert.run("run-1:step-1", "2026-12-20T10:01:00.000Z", "gemini", "m1", "build", "faraday", 1),
  );
  db.close();
});

test("migrateLedger leaves store-shaped tables and user_version untouched", () => {
  const db = new DatabaseSync(":memory:");
  db.exec("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)");
  db.exec("CREATE TABLE runs (id TEXT PRIMARY KEY, state TEXT NOT NULL)");
  db.prepare("INSERT INTO meta (key, value) VALUES (?, ?)").run("schema", "kept");
  db.prepare("INSERT INTO runs (id, state) VALUES (?, ?)").run("run-1", "done");
  db.exec("PRAGMA user_version = 7");

  const beforeSql = schemaSql(db);
  const beforeVersion = userVersion(db);

  migrateLedger(db);

  assert.equal(userVersion(db), beforeVersion);
  assert.equal(beforeVersion, 7);
  const beforeStoreSql = beforeSql.filter((s) => s.startsWith("meta:") || s.startsWith("runs:"));
  const afterStoreSql = schemaSql(db).filter((s) => s.startsWith("meta:") || s.startsWith("runs:"));
  assert.deepEqual(afterStoreSql, beforeStoreSql);
  const meta = db.prepare("SELECT value FROM meta WHERE key = ?").get("schema") as { value: string };
  const run = db.prepare("SELECT state FROM runs WHERE id = ?").get("run-1") as { state: string };
  assert.equal(meta.value, "kept");
  assert.equal(run.state, "done");
  db.close();
});

import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { registerSecrets, searchSessions } from "../packages/kernel/src/index.ts";

function createTestDb(dir: string): DatabaseSync {
  const dbPath = join(dir, "faraday.db");
  const db = new DatabaseSync(dbPath);
  db.exec(`
    CREATE TABLE sessions (
      id TEXT PRIMARY KEY,
      workspace_id TEXT NOT NULL,
      title TEXT NOT NULL,
      created_at INTEGER NOT NULL,
      updated_at INTEGER NOT NULL,
      last_message TEXT,
      turn_count INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE events (
      session_id TEXT NOT NULL,
      seq INTEGER NOT NULL,
      run_id TEXT,
      type TEXT NOT NULL,
      at INTEGER NOT NULL,
      schema_version INTEGER NOT NULL DEFAULT 1,
      data TEXT NOT NULL,
      PRIMARY KEY (session_id, seq)
    );
  `);
  return db;
}

function seed(db: DatabaseSync): void {
  const insSession = db.prepare(
    "INSERT INTO sessions (id, workspace_id, title, created_at, updated_at, last_message, turn_count) VALUES (?, ?, ?, ?, ?, ?, ?)",
  );
  const insEvent = db.prepare(
    "INSERT INTO events (session_id, seq, run_id, type, at, schema_version, data) VALUES (?, ?, ?, ?, ?, ?, ?)",
  );

  insSession.run("s1", "w1", "Refactor Auth Middleware", 100, 300, "All tests pass", 3);
  insSession.run("s2", "w1", "Database Migration Notes", 100, 200, "Checked indexes", 2);
  insSession.run("s3", "w2", "Debug Token Refresh", 100, 250, "Found race condition", 4);

  insEvent.run("s1", 1, "r1", "message.user", 110, 1, JSON.stringify({ text: "Please inspect the JWT signing flow." }));
  insEvent.run(
    "s2",
    1,
    "r2",
    "message.assistant",
    150,
    1,
    JSON.stringify({ text: "The sqlite WAL checkpoint completed cleanly." }),
  );
  insEvent.run(
    "s3",
    1,
    "r3",
    "message.user",
    210,
    1,
    JSON.stringify({ text: "Here is my key super-secret-token-value-123 for debugging." }),
  );
}

test("searchSessions matches title and message body case-insensitively", () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-search-"));
  try {
    const db = createTestDb(dir);
    seed(db);

    const titleHits = searchSessions(db, "auth middleware");
    assert.equal(titleHits.length, 1);
    assert.equal(titleHits[0]?.sessionId, "s1");
    assert.equal(titleHits[0]?.matchKind, "title");

    const bodyHits = searchSessions(db, "WAL CHECKPOINT");
    assert.equal(bodyHits.length, 1);
    assert.equal(bodyHits[0]?.sessionId, "s2");
    assert.equal(bodyHits[0]?.matchKind, "message");
    assert.equal(bodyHits[0]?.seq, 1);

    db.close();
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("searchSessions caps limit and returns empty array for blank query or missing tables", () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-search-limit-"));
  try {
    const db = createTestDb(dir);
    seed(db);

    assert.deepEqual(searchSessions(db, ""), []);
    assert.deepEqual(searchSessions(db, "   \n\t  "), []);

    const limited = searchSessions(db, "e", { limit: 2 });
    assert.equal(limited.length, 2);

    const emptyDb = new DatabaseSync(join(dir, "empty.db"));
    assert.deepEqual(searchSessions(emptyDb, "auth"), []);
    emptyDb.close();
    db.close();
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("searchSessions scrubs registered secrets from snippets", () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-search-secret-"));
  try {
    const db = createTestDb(dir);
    seed(db);
    registerSecrets(["super-secret-token-value-123"]);

    const hits = searchSessions(db, "debugging");
    assert.equal(hits.length, 1);
    assert.equal(hits[0]?.sessionId, "s3");
    assert.ok(!hits[0]!.snippet.includes("super-secret-token-value-123"));

    db.close();
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("searchSessions ignores raw JSON metadata keys and avoids pagination starvation", () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-search-starvation-"));
  try {
    const db = createTestDb(dir);
    const insSession = db.prepare(
      "INSERT INTO sessions (id, workspace_id, title, created_at, updated_at, last_message, turn_count) VALUES (?, ?, ?, ?, ?, ?, ?)",
    );
    const insEvent = db.prepare(
      "INSERT INTO events (session_id, seq, run_id, type, at, schema_version, data) VALUES (?, ?, ?, ?, ?, ?, ?)",
    );

    insSession.run("noisy", "w1", "Noisy Session", 100, 300, null, 20);
    insSession.run("older", "w1", "Older Match", 100, 100, null, 1);

    // 15 newer matching events in the same session (> remaining * 5 when limit=2).
    for (let i = 1; i <= 15; i += 1) {
      insEvent.run("noisy", i, "r1", "message.user", 200 + i, 1, JSON.stringify({ text: `needle event ${i}` }));
    }
    // Metadata-key-only event should not match "meta_only_key".
    insEvent.run("noisy", 16, "r1", "tool.call", 250, 1, JSON.stringify({ meta_only_key: "ignored", text: "unrelated body" }));
    // Older event in a second session must still be found.
    insEvent.run("older", 1, "r2", "message.user", 50, 1, JSON.stringify({ text: "the second needle match" }));

    assert.deepEqual(searchSessions(db, "meta_only_key"), []);

    const hits = searchSessions(db, "needle", { limit: 2 });
    assert.deepEqual(hits.map((h) => h.sessionId), ["noisy", "older"]);

    db.close();
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

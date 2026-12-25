import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { opsBackup } from "../packages/kernel/src/ops.ts";
import type { OpsContext } from "../packages/kernel/src/ops.ts";

function makeTempFixture(): { dataDir: string; db: DatabaseSync; ctx: OpsContext; auditCalls: Array<{ action: string; detail: string; data: unknown }> } {
  const dataDir = mkdtempSync(join(tmpdir(), "faraday-backup-retention-"));
  const dbPath = join(dataDir, "faraday.db");
  const db = new DatabaseSync(dbPath);
  db.exec("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT); INSERT INTO items (name) VALUES ('ok');");
  const auditCalls: Array<{ action: string; detail: string; data: unknown }> = [];
  const ctx = {
    dataDir,
    store: { db },
    audit: (action: string, detail: string, opts?: { data?: unknown }) => {
      auditCalls.push({ action, detail, data: opts?.data });
    },
  } as unknown as OpsContext;
  return { dataDir, db, ctx, auditCalls };
}

test("opsBackup verifies SQLite integrity on a valid database", () => {
  const { dataDir, db, ctx, auditCalls } = makeTempFixture();
  try {
    const result = opsBackup(ctx);
    assert.equal(result.ok, true);
    assert.equal(result.integrityOk, true);
    assert.ok(result.bytes > 0);
    assert.equal(existsSync(result.path), true);
    assert.deepEqual(result.pruned, []);
    assert.equal(auditCalls.length, 1);
    assert.equal(auditCalls[0]?.action, "ops.backup");
  } finally {
    db.close();
    rmSync(dataDir, { recursive: true, force: true });
  }
});

test("opsBackup with keep: 2 prunes oldest backups and leaves unrelated files untouched", () => {
  const { dataDir, db, ctx } = makeTempFixture();
  const backupsDir = join(dataDir, "backups");
  mkdirSync(backupsDir, { recursive: true });
  const old1 = "faraday-2025-01-01T00-00-00-000Z.db";
  const old2 = "faraday-2025-01-02T00-00-00-000Z.db";
  const newestExisting = "faraday-2025-01-03T00-00-00-000Z.db";
  const unrelatedNote = "notes.txt";
  const unrelatedDb = "custom-snapshot.db";
  const decoyLiveName = "faraday.db";
  for (const name of [old1, old2, newestExisting, unrelatedNote, unrelatedDb, decoyLiveName]) {
    writeFileSync(join(backupsDir, name), "data");
  }
  try {
    const result = opsBackup(ctx, { keep: 2 });
    assert.equal(result.ok, true);
    assert.equal(result.integrityOk, true);
    assert.equal(result.pruned.length, 2);
    assert.deepEqual(
      result.pruned.map((p) => basename(p)).sort(),
      [old1, old2].sort(),
    );
    const remaining = readdirSync(backupsDir).sort();
    assert.ok(remaining.includes(basename(result.path)));
    assert.ok(remaining.includes(newestExisting));
    assert.ok(remaining.includes(unrelatedNote));
    assert.ok(remaining.includes(unrelatedDb));
    assert.ok(remaining.includes(decoyLiveName));
    assert.ok(!remaining.includes(old1));
    assert.ok(!remaining.includes(old2));
    assert.equal(existsSync(join(dataDir, "faraday.db")), true);
  } finally {
    db.close();
    rmSync(dataDir, { recursive: true, force: true });
  }
});

test("opsBackup with keep: 0 does not delete the newly created backup", () => {
  const { dataDir, db, ctx } = makeTempFixture();
  try {
    const result = opsBackup(ctx, { keep: 0 });
    assert.equal(result.ok, true);
    assert.equal(result.integrityOk, true);
    assert.deepEqual(result.pruned, []);
    assert.equal(existsSync(result.path), true);
  } finally {
    db.close();
    rmSync(dataDir, { recursive: true, force: true });
  }
});

test("opsBackup does not prune older backups when integrity check fails", () => {
  const { dataDir, db, ctx } = makeTempFixture();
  const backupsDir = join(dataDir, "backups");
  mkdirSync(backupsDir, { recursive: true });
  const old1 = "faraday-2025-01-01T00-00-00-000Z.db";
  const old2 = "faraday-2025-01-02T00-00-00-000Z.db";
  writeFileSync(join(backupsDir, old1), "data");
  writeFileSync(join(backupsDir, old2), "data");
  db.close();
  writeFileSync(join(dataDir, "faraday.db"), "corrupt-not-sqlite");
  const corruptCtx = {
    ...ctx,
    store: {
      db: {
        prepare: () => ({ get: () => ({ busy: 0 }) }),
      },
    },
  } as unknown as OpsContext;
  try {
    const result = opsBackup(corruptCtx, { keep: 1 });
    assert.equal(result.ok, false);
    assert.equal(result.integrityOk, false);
    assert.deepEqual(result.pruned, []);
    assert.equal(existsSync(join(backupsDir, old1)), true);
    assert.equal(existsSync(join(backupsDir, old2)), true);
  } finally {
    rmSync(dataDir, { recursive: true, force: true });
  }
});

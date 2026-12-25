import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";

const SCRIPT = path.resolve(import.meta.dirname, "../scripts/shadow-report.mjs");

function withTempDir(fn: (dir: string) => void): void {
  const dir = mkdtempSync(path.join(os.tmpdir(), "faraday-shadow-report-"));
  try {
    fn(dir);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

function createAuditDb(dbPath: string, rows: Array<{ at: number; kind: string; data: string }> = []): void {
  const db = new DatabaseSync(dbPath);
  try {
    db.exec(`
      CREATE TABLE IF NOT EXISTS audit (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        at INTEGER NOT NULL,
        kind TEXT NOT NULL,
        summary TEXT NOT NULL,
        session_id TEXT,
        run_id TEXT,
        data TEXT NOT NULL
      );
    `);
    const insert = db.prepare("INSERT INTO audit (at, kind, summary, data) VALUES (?, ?, ?, ?)");
    for (const row of rows) {
      insert.run(row.at, row.kind, "test", row.data);
    }
  } finally {
    db.close();
  }
}

function runReport(dbPath: string): string {
  return execFileSync(process.execPath, [SCRIPT, "--db", dbPath], { encoding: "utf8" });
}

test("prints totals, % disagreed, per-kind breakdown, and top disagreements", () => {
  withTempDir((dir) => {
    const dbPath = path.join(dir, "faraday.db");
    const t0 = Date.parse("2026-12-01T00:00:00Z");
    const t1 = Date.parse("2026-12-03T00:00:00Z");
    createAuditDb(dbPath, [
      { at: t0, kind: "router.shadow", data: JSON.stringify({ stepKind: "plan", oldChoice: "a", newChoice: "b", differs: true }) },
      { at: t0, kind: "router.shadow", data: JSON.stringify({ stepKind: "plan", oldChoice: "a", newChoice: "a", differs: false }) },
      { at: t1, kind: "router.shadow", data: JSON.stringify({ stepKind: "build", oldChoice: "a", newChoice: "b", differs: true }) },
      { at: t1, kind: "router.shadow", data: JSON.stringify({ stepKind: "chat", oldChoice: "c", newChoice: "c", differs: false }) },
      { at: t1, kind: "other.event", data: JSON.stringify({ stepKind: "ignored" }) },
    ]);

    const out = runReport(dbPath);
    assert.match(out, /Total:\s+4 comparison\(s\)/);
    assert.match(out, /Agreed:\s+2 \(50\.0%\)/);
    assert.match(out, /Disagreed:\s+2 \(50\.0%\)/);
    assert.match(out, /2026-12-01 to 2026-12-03/);
    assert.match(out, /plan\s+2\s+1\s+1\s+50\.0%/);
    assert.match(out, /build\s+1\s+0\s+1\s+100\.0%/);
    assert.match(out, /chat\s+1\s+1\s+0\s+0\.0%/);
    assert.match(out, /a -> b: 2/);
  });
});

test("converts Unix seconds timestamps to dates", () => {
  withTempDir((dir) => {
    const dbPath = path.join(dir, "faraday.db");
    const t0Sec = Math.floor(Date.parse("2026-12-01T00:00:00Z") / 1000);
    const t1Sec = Math.floor(Date.parse("2026-12-03T00:00:00Z") / 1000);
    createAuditDb(dbPath, [
      { at: t0Sec, kind: "router.shadow", data: JSON.stringify({ stepKind: "plan", oldChoice: "a", newChoice: "a", differs: false }) },
      { at: t1Sec, kind: "router.shadow", data: JSON.stringify({ stepKind: "build", oldChoice: "a", newChoice: "b", differs: true }) },
    ]);

    const out = runReport(dbPath);
    assert.match(out, /2026-12-01 to 2026-12-03/);
    assert.match(out, /Total:\s+2 comparison\(s\)/);
  });
});

test("handles empty audit table cleanly", () => {
  withTempDir((dir) => {
    const dbPath = path.join(dir, "faraday.db");
    createAuditDb(dbPath);
    const out = runReport(dbPath);
    assert.match(out, /No router\.shadow comparisons were found yet\./);
  });
});

test("handles missing database file cleanly", () => {
  withTempDir((dir) => {
    const dbPath = path.join(dir, "missing.db");
    const out = runReport(dbPath);
    assert.match(out, /Database not found:/);
    assert.match(out, /No report to show yet\./);
  });
});

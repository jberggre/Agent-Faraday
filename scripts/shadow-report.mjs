#!/usr/bin/env node
// Read-only scoreboard for `router.shadow` audit rows in faraday.db.
// Usage: node scripts/shadow-report.mjs [--db <path>]
import { existsSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";

function resolveDefaultDb() {
  if (process.env.FARADAY_HOME) {
    return path.join(process.env.FARADAY_HOME, "faraday.db");
  }
  const dataHome = process.env.XDG_DATA_HOME || path.join(os.homedir(), ".local", "share");
  return path.join(dataHome, "faraday", "v2", "faraday.db");
}

const DEFAULT_DB = resolveDefaultDb();
const pct = (part, total) => (total === 0 ? "0.0%" : `${((part / total) * 100).toFixed(1)}%`);
const pad = (text, width) => String(text).padEnd(width);
const fmtDate = (ms) => (Number.isFinite(ms) ? new Date(ms).toISOString().slice(0, 10) : "n/a");

function parseArgs(argv) {
  let dbPath = DEFAULT_DB;
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--db" && argv[i + 1]) dbPath = path.resolve(argv[++i]);
    else if (arg.startsWith("--db=")) dbPath = path.resolve(arg.slice(5));
    else if (arg === "--help" || arg === "-h") return { help: true, dbPath };
    else throw new Error(`Unknown argument: ${arg}`);
  }
  return { help: false, dbPath };
}

function summarizeRows(rows) {
  const byKind = new Map();
  const pairs = new Map();
  let agreed = 0;
  let disagreed = 0;
  let skipped = 0;
  let firstAt = Infinity;
  let lastAt = -Infinity;

  for (const row of rows) {
    let data;
    try { data = JSON.parse(row.data); } catch { skipped += 1; continue; }
    const kind = typeof data.stepKind === "string" ? data.stepKind : "unknown";
    const oldChoice = typeof data.oldChoice === "string" ? data.oldChoice : "unknown";
    const newChoice = typeof data.newChoice === "string" ? data.newChoice : "unknown";
    const differs = typeof data.differs === "boolean" ? data.differs : oldChoice !== newChoice;

    if (typeof row.at === "number" && Number.isFinite(row.at)) {
      const ms = row.at < 1e12 ? row.at * 1000 : row.at;
      firstAt = Math.min(firstAt, ms);
      lastAt = Math.max(lastAt, ms);
    }

    const entry = byKind.get(kind) ?? { total: 0, agreed: 0, disagreed: 0 };
    entry.total += 1;
    if (differs) {
      disagreed += 1;
      entry.disagreed += 1;
      const key = `${oldChoice} -> ${newChoice}`;
      pairs.set(key, (pairs.get(key) ?? 0) + 1);
    } else {
      agreed += 1;
      entry.agreed += 1;
    }
    byKind.set(kind, entry);
  }

  const kinds = [...byKind.entries()]
    .sort((a, b) => b[1].total - a[1].total || a[0].localeCompare(b[0]))
    .map(([kind, stats]) => ({ kind, ...stats }));
  const topPairs = [...pairs.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, 5)
    .map(([pair, count]) => ({ pair, count }));
  return { total: agreed + disagreed, agreed, disagreed, skipped, kinds, topPairs, firstAt, lastAt };
}

function formatReport(dbPath, summary) {
  const lines = ["Shadow Router Scoreboard (read-only)", `Database: ${dbPath}`, ""];
  if (summary.total === 0) {
    lines.push("No router.shadow comparisons were found yet.");
    lines.push("Run Faraday with FARADAY_SHADOW_ROUTER=1 to start collecting shadow data.");
    return lines.join("\n");
  }
  lines.push(
    `Window:    ${fmtDate(summary.firstAt)} to ${fmtDate(summary.lastAt)}`,
    `Total:     ${summary.total} comparison(s)`,
    `Agreed:    ${summary.agreed} (${pct(summary.agreed, summary.total)})`,
    `Disagreed: ${summary.disagreed} (${pct(summary.disagreed, summary.total)})`,
  );
  if (summary.skipped > 0) lines.push(`Skipped:   ${summary.skipped} malformed row(s)`);
  lines.push("", "By step kind:");
  lines.push(`  ${pad("Kind", 12)} ${pad("Total", 7)} ${pad("Agreed", 8)} ${pad("Disagreed", 11)} % Disagreed`);
  for (const k of summary.kinds) {
    lines.push(`  ${pad(k.kind, 12)} ${pad(k.total, 7)} ${pad(k.agreed, 8)} ${pad(k.disagreed, 11)} ${pct(k.disagreed, k.total)}`);
  }
  if (summary.topPairs.length > 0) {
    lines.push("", "Top disagreements (old -> new):");
    for (const p of summary.topPairs) lines.push(`  ${p.pair}: ${p.count}`);
  }
  return lines.join("\n");
}

function main() {
  const { help, dbPath } = parseArgs(process.argv.slice(2));
  if (help) {
    console.log(`Usage: node scripts/shadow-report.mjs [--db <path>]\nDefault database: ${DEFAULT_DB}`);
    return;
  }
  if (!existsSync(dbPath)) {
    console.log(`Shadow Router Scoreboard (read-only)\nDatabase not found: ${dbPath}\nNo report to show yet. Pass --db <path> if your database lives elsewhere.`);
    return;
  }
  const db = new DatabaseSync(dbPath, { readOnly: true });
  try {
    const table = db.prepare("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'audit'").get();
    const rows = table ? db.prepare("SELECT at, data FROM audit WHERE kind = 'router.shadow' ORDER BY seq ASC").all() : [];
    console.log(formatReport(dbPath, summarizeRows(rows)));
  } finally {
    db.close();
  }
}

try {
  main();
} catch (error) {
  console.error(`shadow-report error: ${error instanceof Error ? error.message : String(error)}`);
  process.exitCode = 1;
}

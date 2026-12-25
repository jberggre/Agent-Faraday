#!/usr/bin/env node
// Scans packages/*/src, apps/*/src and tests/ for placeholder hits and compares them
// with scripts/placeholder-baseline.json (path + rule + text, never line numbers).
//   node scripts/placeholder-scan.mjs           check: new hits fail
//   node scripts/placeholder-scan.mjs --update  rewrite the baseline from today's hits
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { scanPlaceholders } from "../packages/kernel/src/placeholderScan.ts";
import { collectSourceFiles, readText, repoRelative } from "./lib/sourceFiles.ts";
import { compareToBaseline, toBaselineEntries } from "./lib/placeholderBaseline.ts";

const REPO = fileURLToPath(new URL("..", import.meta.url));
const BASELINE = join(REPO, "scripts", "placeholder-baseline.json");

export function scanRepo(repoRoot = REPO) {
  const hits = [];
  for (const file of collectSourceFiles(repoRoot, true)) {
    const rel = repoRelative(repoRoot, file);
    hits.push(...scanPlaceholders(readText(file), rel));
  }
  return hits;
}

function main(argv) {
  const hits = scanRepo();

  if (argv.includes("--update")) {
    const entries = toBaselineEntries(hits);
    writeFileSync(BASELINE, `${JSON.stringify(entries, null, 2)}\n`);
    console.log(`placeholder scan: wrote ${entries.length} baseline hits to scripts/placeholder-baseline.json`);
    return 0;
  }

  if (!existsSync(BASELINE)) {
    console.error("placeholder scan: no baseline file. Run: node scripts/placeholder-scan.mjs --update");
    return 1;
  }
  const baseline = JSON.parse(readFileSync(BASELINE, "utf8"));
  const { added, removed } = compareToBaseline(hits, baseline);

  console.log(`placeholder scan: ${hits.length} hits, ${baseline.length} in baseline`);
  if (removed.length > 0) {
    console.log(
      `note: ${removed.length} baseline hit(s) no longer present. Consider a baseline refresh: node scripts/placeholder-scan.mjs --update`,
    );
  }
  if (added.length === 0) {
    console.log("placeholder scan: ok");
    return 0;
  }
  console.error("\nnew placeholder hits (not in scripts/placeholder-baseline.json):");
  for (const h of added) {
    console.error(`  ${h.path}:${h.line}  [${h.rule}]  ${h.text}`);
  }
  console.error("\nRemove the placeholder, or mark an intentional line with the placeholder-ok marker.");
  return 1;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = main(process.argv.slice(2));
}

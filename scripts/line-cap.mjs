#!/usr/bin/env node
// Fails when any source file in packages/*/src or apps/*/src is over its line cap.
// Caps live in scripts/lib/lineCaps.ts (default 2000, ratchet list for older files).
import { pathToFileURL, fileURLToPath } from "node:url";
import { join } from "node:path";
import { collectSourceFiles, readText, repoRelative } from "./lib/sourceFiles.ts";
import { countLines, evaluateCaps, capFor } from "./lib/lineCaps.ts";

const REPO = fileURLToPath(new URL("..", import.meta.url));
const TOP = 10;

export function measureRepo(repoRoot = REPO) {
  return collectSourceFiles(repoRoot, false).map((file) => ({
    path: repoRelative(repoRoot, file),
    lines: countLines(readText(file)),
  }));
}

function main() {
  const files = measureRepo();
  const biggest = [...files].sort((a, b) => b.lines - a.lines || a.path.localeCompare(b.path)).slice(0, TOP);

  console.log(`line cap: ${files.length} source files checked`);
  console.log(`${"lines".padStart(6)}  ${"cap".padStart(6)}  file`);
  for (const f of biggest) {
    console.log(`${String(f.lines).padStart(6)}  ${String(capFor(f.path)).padStart(6)}  ${f.path}`);
  }

  const violations = evaluateCaps(files);
  if (violations.length === 0) {
    console.log("line cap: ok");
    return 0;
  }
  console.error("\nline cap violations:");
  for (const v of violations) {
    console.error(`  ${v.path}: ${v.lines} lines, cap ${v.cap}`);
  }
  return 1;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = main();
}

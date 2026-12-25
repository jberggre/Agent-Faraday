// Helpers for fs_edit_lines: line counts for the new file, and the automatic syntax check
// that runs after a successful edit. The check uses the same sandboxed runner as run_check.

import { existsSync } from "node:fs";
import { extname, resolve } from "node:path";
import { probeSandbox, runCommand } from "@faraday/sys";

export const EDIT_CHECK_TIMEOUT_MS = 60_000;
const CHECK_LINE_LIMIT = 10;

// Counts lines the way lineRangeEdit does: a trailing newline does not add a line.
export function countFileLines(text: string): number {
  const lines = text.split(/\r?\n/);
  if (lines.length > 0 && lines[lines.length - 1] === "") lines.pop();
  return lines.length;
}

// The text of one 1-based inclusive range, or "" when the range does not fit the file.
export function rangeText(source: string, startLine: number, endLine: number): string {
  const lines = source.split(/\r?\n/);
  if (lines.length > 0 && lines[lines.length - 1] === "") lines.pop();
  if (!Number.isInteger(startLine) || !Number.isInteger(endLine) || startLine < 1 || endLine > lines.length || startLine - 1 > endLine) return "";
  return lines.slice(startLine - 1, endLine).join("\n");
}

function shellQuote(value: string): string {
  return `'${value.replace(/'/g, `'\\''`)}'`;
}

// The checker for one file, or null when none applies. Only fixed commands reach the shell:
// the file name is quoted and always starts with ./ so it cannot be read as a flag.
export function checkCommandFor(rel: string, workspaceRoot: string): string | null {
  const ext = extname(rel).toLowerCase();
  if (ext === ".mjs" || ext === ".js" || ext === ".cjs") return `node --check ${shellQuote(`./${rel}`)}`;
  if (ext === ".ts" || ext === ".tsx" || ext === ".mts") {
    const tsc = resolve(workspaceRoot, "node_modules/.bin/tsc");
    if (existsSync(tsc) && existsSync(resolve(workspaceRoot, "tsconfig.json"))) return "node_modules/.bin/tsc --noEmit -p tsconfig.json";
  }
  return null;
}

// Runs the checker for an edited file and returns the lines the model will see.
// It never throws, so a finished write is always reported back.
export async function autoCheck(rel: string, workspaceRoot: string): Promise<string> {
  const command = checkCommandFor(rel, workspaceRoot);
  if (!command) return "Auto-check: no checker for this file type.";
  try {
    const proof = await probeSandbox();
    // Without a proven sandbox nothing runs: the edit was approved, not a shell command.
    if (!proof.proven) return "Auto-check skipped: the sandbox is not proven on this machine. Run run_check to check this file.";
    const result = await runCommand({ workspaceRoot, command, timeoutMs: EDIT_CHECK_TIMEOUT_MS, sandboxed: true, network: false });
    if (result.exitCode === 0 && !result.timedOut) return "Check passed.";
    if (result.timedOut) return "CHECK FAILED:\nThe check timed out after 60 s.";
    const lines = [result.stderr, result.stdout]
      .join("\n")
      .split("\n")
      .map((line) => line.trimEnd())
      .filter((line) => line.trim() !== "");
    const shown = lines.slice(0, CHECK_LINE_LIMIT);
    const more = lines.length - shown.length;
    return ["CHECK FAILED:", ...shown, ...(more > 0 ? [`${more} more`] : [])].join("\n");
  } catch (error) {
    return `CHECK FAILED:\n${error instanceof Error ? error.message : String(error)}`;
  }
}

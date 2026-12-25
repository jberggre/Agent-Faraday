// Whether a changed file is code that something could test or build. Only then is the model asked to run a check:
// asked about a letter or a lone web page, it answers with talk about tests the person never had.

import { existsSync, readFileSync, readdirSync } from "node:fs";
import { dirname, join, resolve, sep } from "node:path";

/** Writing and data, never code. */
const DOCUMENT = /\.(txt|md|markdown|rst|csv|tsv|log|rtf|docx?|odt|pdf)$/i;
const PROJECT_FILES = ["pytest.ini", "pyproject.toml", "Cargo.toml", "go.mod"];
const TEST_FILE = /^test_.*\.py$|_test\.(py|go)$|\.(test|spec)\.(mjs|cjs|js|ts|tsx|jsx)$/;

function read(path: string): string {
  try {
    return readFileSync(path, "utf8");
  } catch {
    return "";
  }
}

function hasCheck(folder: string): boolean {
  try {
    const scripts = (JSON.parse(read(join(folder, "package.json")) || "{}") as { scripts?: Record<string, string> }).scripts ?? {};
    if (scripts.test || scripts.check || scripts.build) return true;
  } catch {
    // A broken package.json is something a check would show.
    return true;
  }
  if (PROJECT_FILES.some((name) => existsSync(join(folder, name)))) return true;
  if (/^(test|check|build)\s*:/m.test(read(join(folder, "Makefile")))) return true;
  return [folder, join(folder, "tests"), join(folder, "test")].some((dir) => {
    try {
      return readdirSync(dir).some((name) => TEST_FILE.test(name));
    } catch {
      return false;
    }
  });
}

/** Looks from the file's own folder up to the workspace, since a project often sits one folder down. */
export function worthChecking(workspaceRoot: string, path: string): boolean {
  if (DOCUMENT.test(path)) return false;
  const root = resolve(workspaceRoot);
  for (let folder = dirname(resolve(root, path)); folder === root || folder.startsWith(root + sep); folder = dirname(folder)) {
    if (hasCheck(folder)) return true;
    if (folder === root) break;
  }
  return false;
}

// The disposable copy that cloud helpers and lanes work in. What is left out or changed depends
// on the privacy policy: secret file names are always left out; with checks on the classic fence
// also drops private paths and files that trip the checks; with checks off key values are redacted.
import { closeSync, cpSync, lstatSync, mkdtempSync, openSync, readSync, realpathSync } from "node:fs";
import { dataDirs, isSignInPath } from "@faraday/sys";
import { tmpdir } from "node:os";
import { basename, join, relative } from "node:path";
import { classifyForLeaving, isFencePrivatePath } from "./fence.ts";
import { type FencePolicy, isFloorSecretName, redactTree } from "./fenceFloor.ts";
import { isProtectedWrite } from "./policy.ts";

export const SKIP_DIRS = new Set([".git", "node_modules", ".venv", "__pycache__", ".pytest_cache", ".faraday", "dist"]);

const MAX_FENCE_BYTES = 512 * 1024;

function fileHasFencedContent(path: string, size: number, keywords: string[]): boolean {
  if (size <= 0) return false;
  const length = Math.min(size, MAX_FENCE_BYTES);
  let fd: number | null = null;
  try {
    fd = openSync(path, "r");
    const buf = Buffer.alloc(length);
    const bytes = readSync(fd, buf, 0, length, 0);
    const slice = buf.subarray(0, bytes);
    if (slice.includes(0)) return false;
    return classifyForLeaving({ text: slice.toString("utf8"), keywords }).blocked;
  } catch {
    return false;
  } finally {
    if (fd !== null) {
      try {
        closeSync(fd);
      } catch {
        // ignore close failure
      }
    }
  }
}

export interface HelperCopy {
  dest: string;
  // Paths (relative to the copy) whose key values were replaced. Their edits are never applied back.
  redacted: string[];
}

// fenceContent: helper copies also run the content checks (when checks are on); lane copies never did.
// redact: false keeps the staging copy verbatim; the helper run that sends it still redacts its own copy.
export function copyWorkspaceFiltered(source: string, policy: FencePolicy, options: { fenceContent: boolean; redact?: boolean }): HelperCopy {
  const dest = mkdtempSync(join(tmpdir(), "faraday-helper-copy-"));
  // Only a data folder inside what is copied: a copy taken from within one is left whole.
  const keptFromCopy = dataDirs().map((data) => join(source, relative(realpathSync(source), data))).filter((data) => data.startsWith(join(source, "/")));
  const realSource = realpathSync(source);
  cpSync(source, dest, {
    recursive: true,
    filter: (src) => {
      if (SKIP_DIRS.has(basename(src))) return false;
      // A project that holds Faraday's data folder does not hand its key and records to a helper.
      if (keptFromCopy.some((data) => src === data)) return false;
      const rel = relative(source, src).replaceAll("\\", "/");
      if (!rel || rel === ".") return true;
      if (isProtectedWrite(rel) || isFloorSecretName(rel) || isSignInPath(join(realSource, rel))) return false;
      if (policy.checks && isFencePrivatePath(rel)) return false;
      let stat;
      try {
        stat = lstatSync(src);
      } catch {
        return false;
      }
      if (stat.isSymbolicLink()) return false;
      if (!stat.isFile()) return true;
      if (policy.checks && options.fenceContent) return !fileHasFencedContent(src, stat.size, policy.keywords);
      return true;
    },
  });
  const redacted = policy.checks || options.redact === false ? [] : redactTree(dest);
  return { dest, redacted };
}

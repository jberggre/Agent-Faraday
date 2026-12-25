// Read-only workspace file access for the Files panel.
// Every path is checked lexically, then against its real location on disk, so
// symlinks cannot lead outside the workspace. Protected files (.env, keys) and
// .git internals are never listed or read.

import { closeSync, openSync, readSync, readdirSync, realpathSync, statSync, readFileSync } from "node:fs";
import { join, relative, resolve, sep } from "node:path";
import { isProtectedRead } from "@faraday/kernel";
import { isSignInPath } from "@faraday/sys";

export const MAX_VIEW_BYTES = 256 * 1024;

export class WorkspacePathError extends Error {
  readonly status: number;
  constructor(message: string, status = 400) {
    super(message);
    this.status = status;
  }
}

export interface TreeEntry {
  name: string;
  path: string;
  kind: "dir" | "file";
  size?: number;
}

export interface FileView {
  path: string;
  size: number;
  binary: boolean;
  truncated: boolean;
  content: string;
}

function isHiddenSegment(segment: string): boolean {
  return segment === ".git";
}

// True when a workspace-relative path (forward slashes) is hidden or protected.
function isHiddenRel(rel: string): boolean {
  return rel.split("/").some(isHiddenSegment) || isProtectedRead(rel);
}

// Turns a client-supplied relative path into a real path inside the workspace.
// Returns the workspace-relative form (forward slashes) and the absolute path.
export function resolveWorkspacePath(workspaceRoot: string, relPath: string): { rel: string; full: string } {
  if (relPath.includes("\0")) throw new WorkspacePathError("Invalid path.");
  if (relPath.startsWith("/") || relPath.startsWith("\\") || relPath.startsWith("~") || /^[A-Za-z]:/.test(relPath)) {
    throw new WorkspacePathError("Use a path relative to the workspace.");
  }
  const segments = relPath.split(/[\\/]+/).filter((segment) => segment.length > 0 && segment !== ".");
  if (segments.some((segment) => segment === "..")) throw new WorkspacePathError("Path escapes the workspace.", 403);
  if (segments.some(isHiddenSegment) || isProtectedRead(segments.join("/"))) {
    throw new WorkspacePathError("This file is protected and cannot be shown.", 403);
  }

  let realRoot: string;
  try {
    realRoot = realpathSync(resolve(workspaceRoot));
  } catch {
    throw new WorkspacePathError("The workspace folder is missing.", 404);
  }
  const lexical = resolve(realRoot, ...segments);
  if (lexical !== realRoot && !lexical.startsWith(realRoot + sep)) {
    throw new WorkspacePathError("Path escapes the workspace.", 403);
  }
  let real: string;
  try {
    real = realpathSync(lexical);
  } catch {
    throw new WorkspacePathError("Not found.", 404);
  }
  if (real !== realRoot && !real.startsWith(realRoot + sep)) {
    throw new WorkspacePathError("Path escapes the workspace through a symbolic link.", 403);
  }
  // A symlink may point at a protected file or .git internals inside the workspace.
  if (isHiddenRel(relative(realRoot, real).split(sep).join("/")) || isSignInPath(real)) {
    throw new WorkspacePathError("This file is protected and cannot be shown.", 403);
  }
  return { rel: segments.join("/"), full: real };
}

export function listWorkspaceTree(workspaceRoot: string, relPath: string): { path: string; entries: TreeEntry[] } {
  const { rel, full } = resolveWorkspacePath(workspaceRoot, relPath || ".");
  const realRoot = realpathSync(resolve(workspaceRoot));
  if (!statSync(full).isDirectory()) throw new WorkspacePathError("Not a folder.");
  const entries: TreeEntry[] = [];
  for (const name of readdirSync(full)) {
    if (isHiddenSegment(name)) continue;
    const childRel = rel ? `${rel}/${name}` : name;
    if (isProtectedRead(childRel)) continue;
    let target: string;
    let stats;
    try {
      target = realpathSync(join(full, name));
      if (target !== realRoot && !target.startsWith(realRoot + sep)) continue; // symlink leaves the workspace: hidden
      if (isHiddenRel(relative(realRoot, target).split(sep).join("/")) || isSignInPath(target)) continue; // protected file, or a link to one
      stats = statSync(target);
    } catch {
      continue; // broken symlink or unreadable entry
    }
    if (stats.isDirectory()) entries.push({ name, path: childRel, kind: "dir" });
    else if (stats.isFile()) entries.push({ name, path: childRel, kind: "file", size: stats.size });
  }
  entries.sort((a, b) => (a.kind === b.kind ? a.name.localeCompare(b.name) : a.kind === "dir" ? -1 : 1));
  return { path: rel, entries };
}

export function readWorkspaceFile(workspaceRoot: string, relPath: string, maxBytes = MAX_VIEW_BYTES): FileView {
  const { rel, full } = resolveWorkspacePath(workspaceRoot, relPath);
  const stats = statSync(full);
  if (!stats.isFile()) throw new WorkspacePathError("Not a file.");
  const length = Math.min(stats.size, maxBytes);
  const buffer = Buffer.alloc(length);
  const fd = openSync(full, "r");
  try {
    readSync(fd, buffer, 0, length, 0);
  } finally {
    closeSync(fd);
  }
  const binary = buffer.subarray(0, Math.min(length, 8000)).includes(0);
  return {
    path: rel,
    size: stats.size,
    binary,
    truncated: stats.size > maxBytes,
    content: binary ? "" : buffer.toString("utf8"),
  };
}

// Reads .git/HEAD directly. No process is started.
export function readGitBranch(workspaceRoot: string): string | undefined {
  try {
    const head = readFileSync(join(resolve(workspaceRoot), ".git", "HEAD"), "utf8").trim();
    const match = /^ref: refs\/heads\/(.+)$/.exec(head);
    if (match) return match[1];
    return head.length >= 7 ? `detached ${head.slice(0, 7)}` : undefined;
  } catch {
    return undefined;
  }
}

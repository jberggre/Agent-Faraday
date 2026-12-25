// Workspace Files endpoint: nothing may leave the workspace, including via symlinks,
// and the routes sit behind the local token.

import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { listWorkspaceTree, readWorkspaceFile, resolveWorkspacePath, WorkspacePathError } from "../apps/daemon/src/files.ts";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import type { FaradayServer } from "../apps/daemon/src/server.ts";
import { tempDir } from "./helpers.ts";

function setup(): { root: string; outside: string; cleanup: () => void } {
  const base = mkdtempSync(join(tmpdir(), "faraday-files-"));
  const root = join(base, "workspace");
  const outside = join(base, "outside");
  mkdirSync(join(root, "src"), { recursive: true });
  mkdirSync(join(root, ".git"), { recursive: true });
  mkdirSync(outside, { recursive: true });
  writeFileSync(join(root, "src", "index.ts"), "export const ok = true;\n");
  writeFileSync(join(root, ".env"), "SECRET=1\n");
  writeFileSync(join(root, ".git", "config"), "[core]\n");
  writeFileSync(join(root, "bin.dat"), Buffer.from([1, 0, 2, 0, 3]));
  writeFileSync(join(outside, "notes.txt"), "outside notes\n");
  symlinkSync(outside, join(root, "linked-dir"));
  symlinkSync(join(outside, "notes.txt"), join(root, "linked-file.txt"));
  return { root, outside, cleanup: () => rmSync(base, { recursive: true, force: true }) };
}

test("files: reads a normal file inside the workspace", () => {
  const { root, cleanup } = setup();
  try {
    const view = readWorkspaceFile(root, "src/index.ts");
    assert.equal(view.path, "src/index.ts");
    assert.match(view.content, /export const ok/);
    assert.equal(view.binary, false);
    assert.equal(view.truncated, false);
  } finally {
    cleanup();
  }
});

test("files: refuses parent traversal and absolute paths", () => {
  const { root, cleanup } = setup();
  try {
    assert.throws(() => resolveWorkspacePath(root, "../outside/notes.txt"), WorkspacePathError);
    assert.throws(() => resolveWorkspacePath(root, "src/../../outside/notes.txt"), WorkspacePathError);
    assert.throws(() => resolveWorkspacePath(root, "/etc/passwd"), WorkspacePathError);
    assert.throws(() => resolveWorkspacePath(root, "~/.ssh/id_rsa"), WorkspacePathError);
    assert.throws(() => resolveWorkspacePath(root, "a\0b"), WorkspacePathError);
  } finally {
    cleanup();
  }
});

test("files: refuses symlinks that point outside the workspace", () => {
  const { root, cleanup } = setup();
  try {
    assert.throws(() => readWorkspaceFile(root, "linked-file.txt"), /symbolic link/);
    assert.throws(() => readWorkspaceFile(root, "linked-dir/notes.txt"), /symbolic link/);
    assert.throws(() => listWorkspaceTree(root, "linked-dir"), /symbolic link/);
    const names = listWorkspaceTree(root, "").entries.map((entry) => entry.name);
    assert.ok(!names.includes("linked-dir"), "outside directory symlink is hidden from the tree");
    assert.ok(!names.includes("linked-file.txt"), "outside file symlink is hidden from the tree");
  } finally {
    cleanup();
  }
});

test("files: protected files and .git internals are hidden and unreadable", () => {
  const { root, cleanup } = setup();
  try {
    const names = listWorkspaceTree(root, "").entries.map((entry) => entry.name);
    assert.ok(!names.includes(".git"));
    assert.ok(!names.includes(".env"));
    assert.throws(() => readWorkspaceFile(root, ".env"), /protected/);
    assert.throws(() => readWorkspaceFile(root, ".git/config"), /protected/);
  } finally {
    cleanup();
  }
});

test("files: binary files are flagged and not returned as text", () => {
  const { root, cleanup } = setup();
  try {
    const view = readWorkspaceFile(root, "bin.dat");
    assert.equal(view.binary, true);
    assert.equal(view.content, "");
  } finally {
    cleanup();
  }
});

test("files: tree lists folders first and reports the workspace root", () => {
  const { root, cleanup } = setup();
  try {
    const tree = listWorkspaceTree(root, "");
    assert.equal(tree.path, "");
    assert.equal(tree.entries[0]?.kind, "dir");
    assert.equal(tree.entries[0]?.name, "src");
    assert.ok(tree.entries.some((entry) => entry.name === "bin.dat" && entry.kind === "file"));
  } finally {
    cleanup();
  }
});

test("files: daemon routes require the local token", async (t) => {
  const tmp = tempDir();
  const { root, cleanup } = setup();
  const webDist = join(tmp.dir, "web");
  mkdirSync(webDist, { recursive: true });
  writeFileSync(join(webDist, "index.html"), "<!doctype html><html><head></head><body></body></html>", "utf8");
  const running: FaradayServer = await createFaradayServer({
    dataDir: join(tmp.dir, "data"),
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: "files-token-123",
    webDist,
  });
  t.after(async () => {
    const closed = running.close();
    running.server.closeAllConnections?.();
    await closed;
    cleanup();
    tmp.cleanup();
  });
  const base = running.url.replace(/\/$/, "");
  const created = await fetch(`${base}/api/workspaces`, {
    method: "POST",
    headers: { authorization: "Bearer files-token-123", "content-type": "application/json" },
    body: JSON.stringify({ path: root, name: "Files test" }),
  });
  const workspace = (await created.json()) as { id: string };
  const denied = await fetch(`${base}/api/workspaces/${workspace.id}/tree?path=`);
  assert.equal(denied.status, 401);
  const allowed = await fetch(`${base}/api/workspaces/${workspace.id}/tree?path=`, {
    headers: { authorization: "Bearer files-token-123" },
  });
  assert.equal(allowed.status, 200);
  const escaped = await fetch(`${base}/api/workspaces/${workspace.id}/file?path=${encodeURIComponent("../outside/notes.txt")}`, {
    headers: { authorization: "Bearer files-token-123" },
  });
  assert.equal(escaped.status, 403);
});

test("files: a symlink inside the workspace cannot reach a protected file", () => {
  const { root, cleanup } = setup();
  try {
    symlinkSync(join(root, ".env"), join(root, "notes.txt"));
    symlinkSync(join(root, ".git", "config"), join(root, "x"));
    assert.throws(() => readWorkspaceFile(root, "notes.txt"), /protected/);
    assert.throws(() => readWorkspaceFile(root, "x"), /protected/);
    const names = listWorkspaceTree(root, "").entries.map((entry) => entry.name);
    assert.ok(!names.includes("notes.txt"), "symlink to .env is hidden from the tree");
    assert.ok(!names.includes("x"), "symlink to .git internals is hidden from the tree");
  } finally {
    cleanup();
  }
});

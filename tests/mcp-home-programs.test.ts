// Programs under the owner's home run only from Faraday's mcp-servers folder. The check uses the real
// path (symlinks resolved), applies at approval and at start, and leaves programs outside home alone.
// Fake homes live under /var/tmp so nothing here depends on the real home folder.
import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { checkSpec, resolveCommand, type HomePlaces } from "../packages/kernel/src/mcpPolicy.ts";
import { McpStore } from "../packages/kernel/src/mcpStore.ts";
import { createMcpManager } from "../packages/kernel/src/mcpManager.ts";
import { scrubSecrets } from "../packages/kernel/src/secretScrub.ts";
import { mcpSandboxArgs, spawnMcpProcess } from "../apps/sys/src/mcpProcess.ts";

function fixture(t: { after(fn: () => void): void }) {
  const root = mkdtempSync(join("/var/tmp", "faraday-home-rule-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const home = join(root, "home");
  const serversDir = join(home, ".local", "share", "faraday", "v2", "mcp-servers");
  mkdirSync(serversDir, { recursive: true });
  const places: HomePlaces = { home, serversDir };
  const program = (dir: string, name: string): string => {
    mkdirSync(dir, { recursive: true });
    const file = join(dir, name);
    writeFileSync(file, "#!/bin/sh\nexit 0\n");
    chmodSync(file, 0o755);
    return file;
  };
  const refusal = (path: string): string =>
    `Programs inside your home folder must be placed in the Faraday mcp-servers folder (${serversDir}) so the sandbox can run them.`;
  return { root, home, serversDir, places, program, refusal };
}

test("a program inside home but outside the mcp-servers folder is refused", (t) => {
  const f = fixture(t);
  const tool = f.program(join(f.home, "bin"), "tool");
  const verdict = checkSpec({ command: tool, args: [], envNames: [] }, 0, resolveCommand(tool), f.places);
  assert.deepEqual(verdict, { ok: false, reason: f.refusal(tool) });
});

test("a program inside the mcp-servers folder is allowed", (t) => {
  const f = fixture(t);
  const tool = f.program(f.serversDir, "tool");
  assert.deepEqual(checkSpec({ command: tool, args: [], envNames: [] }, 0, resolveCommand(tool), f.places), { ok: true });
});

test("a symlink in the mcp-servers folder that points into home elsewhere is refused", (t) => {
  const f = fixture(t);
  const tool = f.program(join(f.home, "bin"), "tool");
  const link = join(f.serversDir, "link");
  symlinkSync(tool, link);
  const resolved = resolveCommand(link);
  assert.equal(resolved, realpathSync(tool), "the resolved path is the real file in home");
  assert.deepEqual(checkSpec({ command: link, args: [], envNames: [] }, 0, resolved, f.places), {
    ok: false,
    reason: f.refusal(tool),
  });
});

test("a program outside home is allowed as before", (t) => {
  const f = fixture(t);
  const tool = f.program(join(f.root, "opt", "tools"), "tool");
  assert.deepEqual(checkSpec({ command: tool, args: [], envNames: [] }, 0, resolveCommand(tool), f.places), { ok: true });
});

test("without a home rule the policy check is unchanged", (t) => {
  const f = fixture(t);
  const tool = f.program(join(f.home, "bin"), "tool");
  assert.deepEqual(checkSpec({ command: tool, args: [], envNames: [] }, 0, resolveCommand(tool)), { ok: true });
});

test("approval refuses a program under home that is outside the mcp-servers folder", (t) => {
  const f = fixture(t);
  const configDir = join(f.root, "config");
  mkdirSync(configDir, { recursive: true });
  const tool = f.program(join(f.home, "bin"), "tool");
  const store = new McpStore(configDir, f.places);
  const added = store.add({ label: "Tool", command: tool, args: [], envNames: [] });
  assert.equal(added.ok, true);
  if (!added.ok) return;
  assert.deepEqual(store.approve(added.record.id), { ok: false, reason: f.refusal(tool) });
  assert.equal(store.isRecordApproved(added.record.id), false);
});

test("start refuses an approved record whose program is under home outside the mcp-servers folder", async (t) => {
  const f = fixture(t);
  const configDir = join(f.root, "config");
  mkdirSync(configDir, { recursive: true });
  const tool = f.program(join(f.home, "bin"), "tool");
  // Approved before the home rule existed: same file, same hash, so only the start-time check can refuse it.
  const before = new McpStore(configDir, { home: "/", serversDir: "" });
  const added = before.add({ label: "Tool", command: tool, args: [], envNames: [] });
  assert.equal(added.ok, true);
  if (!added.ok) return;
  assert.equal(before.approve(added.record.id).ok, true);
  before.setEnabled(added.record.id, true);

  const after = new McpStore(configDir, f.places);
  let spawned = 0;
  const manager = createMcpManager({
    store: after,
    workspaceRoot: join(f.root, "workspace"),
    passEnv: {},
    scrub: (text, secrets) => scrubSecrets(text, secrets),
    spawn: () => {
      spawned++;
      throw new Error("must not spawn");
    },
  });
  const started = await manager.start(added.record.id);
  assert.deepEqual(started, { ok: false, reason: f.refusal(tool) });
  assert.equal(spawned, 0);
});

test("spawnMcpProcess refuses a program under home outside the mcp-servers folder before anything is spawned", (t) => {
  const f = fixture(t);
  const tool = f.program(join(f.home, "bin"), "tool");
  const unproven = { backend: "bwrap-missing", proven: false, detail: "not needed for this refusal", checks: [] };
  assert.throws(
    () =>
      spawnMcpProcess(
        { command: tool, args: [], envNames: [] },
        { workspaceRoot: join(f.root, "ws"), passEnv: {}, approvedHash: "", proof: unproven, home: f.home, serversDir: f.serversDir },
      ),
    (error: Error) => error.message === f.refusal(tool),
  );
});

test("the sandbox binds the mcp-servers folder read-only, only when it exists", (t) => {
  const f = fixture(t);
  const real = realpathSync(f.serversDir);
  const base = { workspaceRoot: join(f.home, "ws"), home: f.home, file: "/bin/true", args: [], network: false, hiddenFiles: [] };
  const hasBind = (args: string[], dir: string): boolean =>
    args.some((arg, i) => arg === "--ro-bind" && args[i + 1] === dir && args[i + 2] === dir);

  const present = mcpSandboxArgs({ ...base, serversDir: f.serversDir });
  assert.ok(hasBind(present, real), "the folder is bound back in read-only");
  assert.ok(present.indexOf(real) > present.indexOf(f.home), "the bind comes after the home tmpfs");

  const missing = join(f.home, "not-yet");
  assert.equal(hasBind(mcpSandboxArgs({ ...base, serversDir: missing }), missing), false);
  assert.equal(hasBind(mcpSandboxArgs(base), f.serversDir), false, "no folder given, no bind");
});

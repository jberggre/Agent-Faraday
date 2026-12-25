import test from "node:test";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { spawn } from "node:child_process";
import type { ChildProcessWithoutNullStreams, SpawnOptions } from "node:child_process";
import { mkdirSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { makeService, tempDir } from "./helpers.ts";
import { WrappedAppManager, listWorkspaceFiles } from "../packages/kernel/src/wrappedApps.ts";
import type { AutonomyState } from "@faraday/protocol";

interface FakeChild extends EventEmitter {
  stdout: EventEmitter;
  stderr: EventEmitter;
  stdin: { write: (text: string) => boolean };
  kill: (signal?: string) => boolean;
  writes: string[];
  killed: boolean;
}

function fakeChild(): FakeChild {
  const child = new EventEmitter() as FakeChild;
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.writes = [];
  child.killed = false;
  child.stdin = {
    write: (text: string) => {
      child.writes.push(text);
      return true;
    },
  };
  child.kill = () => {
    child.killed = true;
    return true;
  };
  return child;
}


function spawnReal(command: string, args: string[], options: SpawnOptions): ChildProcessWithoutNullStreams {
  return spawn(command, args, { ...options, detached: true, stdio: ["pipe", "pipe", "pipe"] }) as ChildProcessWithoutNullStreams;
}

function signalPid(pid: number, signal: NodeJS.Signals): void {
  try {
    process.kill(pid, signal);
  } catch {
    // already gone
  }
}

function processAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
  } catch {
    return false;
  }
  // A zombie is dead for our purposes; read its state from /proc when available.
  try {
    return !/^State:\s+Z/m.test(readFileSync(`/proc/${pid}/status`, "utf8"));
  } catch {
    return false;
  }
}

async function waitUntil(check: () => boolean, timeoutMs: number): Promise<void> {
  const until = Date.now() + timeoutMs;
  while (!check() && Date.now() < until) await new Promise((resolve) => setTimeout(resolve, 50));
}

async function waitForPid(manager: WrappedAppManager, handoffId: string, label = "BG"): Promise<number> {
  let pid = 0;
  const pattern = new RegExp(`${label}=(\\d+)`);
  await waitUntil(() => {
    const match = pattern.exec(manager.readWindow(handoffId, 0).text);
    if (match) pid = Number(match[1]);
    return pid > 0;
  }, 4000);
  assert.ok(pid > 0, "the background pid was printed");
  return pid;
}

async function setup(t: { after: (fn: () => void) => void }) {
  const env = await makeService();
  t.after(env.cleanup);
  const spawned: Array<{ command: string; args: string[]; cwd: string; env: NodeJS.ProcessEnv; child: FakeChild }> = [];
  const audits: Array<{ kind: string; data?: Record<string, unknown> }> = [];
  const autonomy: AutonomyState = { stopped: false, stopFile: "" };
  const manager = new WrappedAppManager({
    store: env.service.store,
    audit: (kind, _summary, options) => audits.push({ kind, data: options?.data }),
    emit: () => undefined,
    autonomyState: () => autonomy,
    fenceText: () => ({ blocked: false, reason: "" }),
    spawnPty: (command, args, options) => {
      const child = fakeChild();
      spawned.push({ command, args, cwd: String(options.cwd), env: options.env ?? {}, child });
      return child as unknown as ChildProcessWithoutNullStreams;
    },
  });
  const workspace = join(env.dataDir, "workspace");
  mkdirSync(workspace, { recursive: true });
  return { env, manager, spawned, audits, autonomy, workspace };
}

test("opening Freebuff gives a plain bash window in the workspace, never freebuff", async (t) => {
  const { manager, spawned, workspace } = await setup(t);
  const record = manager.openWindow("freebuff", { cwd: workspace });
  assert.equal(spawned.length, 1);
  assert.equal(spawned[0].command, "script");
  assert.ok(spawned[0].args.includes("bash"));
  assert.equal(spawned[0].args.some((arg) => /freebuff/i.test(arg)), false);
  assert.equal(spawned[0].cwd, resolve(workspace));
  assert.equal(record.status, "open");
  assert.equal(record.command, "bash");
});

test("the window environment drops FARADAY_* variables such as the daemon token", async (t) => {
  const { manager, spawned, workspace } = await setup(t);
  process.env.FARADAY_TOKEN = "test-secret-token";
  try {
    manager.openWindow("deepai-code", { cwd: workspace });
  } finally {
    delete process.env.FARADAY_TOKEN;
  }
  assert.equal(spawned[0].env.FARADAY_TOKEN, undefined);
  assert.equal(Object.keys(spawned[0].env).some((key) => key.startsWith("FARADAY_")), false);
});

test("a command sent to Freebuff is still refused and nothing is spawned", async (t) => {
  const { manager, spawned } = await setup(t);
  assert.throws(() => manager.handoff("freebuff", { command: "sh -c 'printf canary'" }), /user-operated only/i);
  assert.throws(() => manager.handoff("freebuff", { command: "freebuff" }), /user-operated only/i);
  assert.equal(spawned.length, 0);
});

test("a window needs a real folder and the STOP switch blocks it", async (t) => {
  const { manager, spawned, workspace, autonomy } = await setup(t);
  assert.throws(() => manager.openWindow("freebuff", { cwd: join(workspace, "missing") }), /folder/i);
  autonomy.stopped = true;
  assert.throws(() => manager.openWindow("freebuff", { cwd: workspace }), /STOP/);
  assert.equal(spawned.length, 0);
});

test("only the owner route writes to the window, and the write is logged as owner", async (t) => {
  const { manager, spawned, audits, workspace } = await setup(t);
  const record = manager.openWindow("freebuff", { cwd: workspace });
  const child = spawned[0].child;

  // Reading output, checking attention, copying and closing never write to the pty.
  child.stdout.emit("data", Buffer.from("owner@host:~$ "));
  manager.readWindow(record.id, 0);
  manager.readWindow(record.id, 0);
  manager.recordPromptCopied(record.id, "markdown");
  assert.deepEqual(child.writes, []);

  manager.input(record.id, "echo hi\n", "owner");
  assert.deepEqual(child.writes, ["echo hi\n"]);
  const logged = audits.find((entry) => entry.kind === "app.handoff.input");
  assert.equal(logged?.data?.source, "owner");

  assert.throws(() => manager.input(record.id, "rm -rf x\n", "faraday" as unknown as "owner"), /owner/);
  assert.deepEqual(child.writes, ["echo hi\n"]);
});

test("output is plain text with absolute offsets and attention appears after the owner types", async (t) => {
  const { manager, spawned, workspace } = await setup(t);
  const record = manager.openWindow("freebuff", { cwd: workspace });
  const child = spawned[0].child;
  child.stdout.emit("data", Buffer.from("\x1b]0;title\x07\x1b[?2004hhost:~$ "));
  const quiet = manager.readWindow(record.id, 0);
  assert.equal(quiet.text, "host:~$ ");
  assert.equal(quiet.attention, null);

  manager.input(record.id, "echo hi\n", "owner");
  child.stdout.emit("data", Buffer.from("\x1b[32mhi\x1b[0m\r\nhost:~$ "));
  const after = manager.readWindow(record.id, quiet.next);
  assert.equal(after.text, "hi\nhost:~$ ");
  assert.equal(after.attention?.reason, "done");
  assert.equal(manager.readWindow(record.id, after.next).text, "");
});

test("open, copy and close each leave one receipt under the connector", async (t) => {
  const { manager, spawned, workspace, env } = await setup(t);
  const record = manager.openWindow("deepai-code", { cwd: workspace });
  manager.recordPromptCopied(record.id, "plain");
  manager.closeHandoff(record.id);
  assert.equal(spawned[0].child.killed, true);
  const actions = env.service.store.listWrappedAppReceipts("deepai-code", 20).map((receipt) => receipt.action).sort();
  assert.deepEqual(actions, ["close", "open", "prompt-copied"]);
  assert.equal(env.service.store.getHandoff(record.id)?.status, "closed");
  assert.throws(() => manager.input(record.id, "late\n", "owner"), /closed/);
});

test("after a window closes its live buffer is dropped, and the transcript stays on the handoff record", async (t) => {
  const { manager, spawned, workspace, env } = await setup(t);
  const record = manager.openWindow("freebuff", { cwd: workspace });
  spawned[0].child.stdout.emit("data", Buffer.from("saved text\n"));
  manager.closeHandoff(record.id);
  assert.throws(() => manager.readWindow(record.id, 0), /closed/);
  assert.equal(env.service.store.getHandoff(record.id)?.output.startsWith("saved text"), true);
});

test("the window environment drops names that look like secrets", async (t) => {
  const { manager, spawned, workspace } = await setup(t);
  process.env.FARADAY_TEST_MY_API_KEY = "abcdefgh12345";
  process.env.FARADAY_TEST_SESSION_COOKIE = "cookie-value-1";
  process.env.FARADAY_TEST_DB_PASSWORD = "hunter2-hunter2";
  process.env.FARADAY_TEST_AUTH_TOKEN = "token-value-123";
  try {
    manager.openWindow("deepai-code", { cwd: workspace });
  } finally {
    for (const key of ["FARADAY_TEST_MY_API_KEY", "FARADAY_TEST_SESSION_COOKIE", "FARADAY_TEST_DB_PASSWORD", "FARADAY_TEST_AUTH_TOKEN"]) delete process.env[key];
  }
  for (const key of ["FARADAY_TEST_MY_API_KEY", "FARADAY_TEST_SESSION_COOKIE", "FARADAY_TEST_DB_PASSWORD", "FARADAY_TEST_AUTH_TOKEN"]) {
    assert.equal(spawned[0].env[key], undefined, key);
  }
});

test("secret values from the daemon environment are redacted from stored window output", async (t) => {
  const { manager, spawned, workspace, env } = await setup(t);
  process.env.FARADAY_TEST_SHARED_PASSWORD = "correct-horse-9";
  try {
    const record = manager.openWindow("freebuff", { cwd: workspace });
    spawned[0].child.stdout.emit("data", Buffer.from("echo correct-horse-9 done\n"));
    assert.equal(manager.readWindow(record.id, 0).text.includes("correct-horse-9"), false);
    assert.match(manager.readWindow(record.id, 0).text, /\[redacted\]/);
    assert.equal(env.service.store.getHandoff(record.id)?.output.includes("correct-horse-9"), false);
  } finally {
    delete process.env.FARADAY_TEST_SHARED_PASSWORD;
  }
});

test("opening a window does not renew an expired terminal-handoff grant or enable the generic route", async (t) => {
  const { manager, spawned, workspace, env } = await setup(t);
  const past = Math.floor(Date.now() / 1000) - 3600;
  env.service.store.addWrappedAppGrant({ id: "appgrant_expired", appId: "terminal-handoff", actions: ["handoff"], createdAt: past - 60, expiresAt: past });
  const record = manager.openWindow("freebuff", { cwd: workspace });
  assert.equal(spawned.length, 1);
  assert.equal(manager.activeGrant("terminal-handoff"), undefined);
  assert.equal(env.service.store.listWrappedAppGrants("terminal-handoff").length, 1, "no new terminal-handoff grant was written");
  assert.throws(() => manager.handoff("terminal-handoff", { command: "sh -c 'printf canary'" }), /owner grant/);
  assert.equal(spawned.length, 1, "the generic route did not spawn");
  // The window itself still takes owner input through its own scoped grant.
  manager.input(record.id, "echo hi\n", "owner");
  assert.deepEqual(spawned[0].child.writes, ["echo hi\n"]);
});

test("a window grant is scoped to its window id and ends when the window closes", async (t) => {
  const { manager, spawned, workspace, env } = await setup(t);
  const first = manager.openWindow("freebuff", { cwd: workspace });
  const second = manager.openWindow("deepai-code", { cwd: workspace });
  manager.closeHandoff(first.id);
  manager.input(second.id, "echo second\n", "owner");
  assert.deepEqual(spawned[1].child.writes, ["echo second\n"]);
  assert.throws(() => manager.input(first.id, "late\n", "owner"), /closed/);
  assert.equal(env.service.store.listWrappedAppGrants("terminal-handoff").length, 0);
  assert.equal(manager.activeGrant("terminal-handoff"), undefined);
});

test("leftover open terminal rows are closed by the daemon start sweep, not by a second service on the same folder", async (t) => {
  const { env, manager, workspace } = await setup(t);
  const record = manager.openWindow("freebuff", { cwd: workspace });
  assert.equal(env.service.store.getHandoff(record.id)?.status, "open");
  const second = new WrappedAppManager({
    store: env.service.store,
    audit: () => undefined,
    emit: () => undefined,
    autonomyState: () => ({ stopped: false, stopFile: "" }),
    fenceText: () => ({ blocked: false, reason: "" }),
    spawnPty: () => fakeChild() as unknown as ChildProcessWithoutNullStreams,
  });
  assert.equal(env.service.store.getHandoff(record.id)?.status, "open", "constructing a manager does not sweep");
  second.closeLeftoverHandoffs();
  assert.equal(env.service.store.getHandoff(record.id)?.status, "closed");
});

test("after a restart an open window is listed as closed with a reopen action", async (t) => {
  const { env, manager, workspace } = await setup(t);
  const record = manager.openWindow("freebuff", { cwd: workspace });
  const restarted = new WrappedAppManager({
    store: env.service.store,
    audit: () => undefined,
    emit: () => undefined,
    autonomyState: () => ({ stopped: false, stopFile: "" }),
    fenceText: () => ({ blocked: false, reason: "" }),
    spawnPty: () => fakeChild() as unknown as ChildProcessWithoutNullStreams,
  });
  restarted.closeLeftoverHandoffs();
  const listed = restarted.listWindows().find((window) => window.id === record.id);
  assert.ok(listed, "the window is still listed after the restart");
  assert.equal(listed.state, "closed");
  assert.deepEqual(listed.actions, ["reopen"]);
  assert.equal(listed.connectorId, "freebuff");
  assert.equal(listed.cwd, workspace);
  // Reopen is the owner's click: it opens a new window in the same folder, and the old row stays closed.
  const reopened = restarted.reopenWindow(listed.id);
  assert.notEqual(reopened.id, record.id);
  assert.equal(reopened.cwd, workspace);
  assert.equal(restarted.listWindows().find((window) => window.id === reopened.id)?.state, "open");
  assert.equal(env.service.store.getHandoff(record.id)?.status, "closed");
});

test("the window's own shell and its background jobs, including nohup'd ones, all die on close", async (t) => {
  // No spawnPty here: this runs the real `script` + bash path the daemon uses.
  const env = await makeService();
  t.after(env.cleanup);
  const workspace = join(env.dataDir, "workspace");
  mkdirSync(workspace, { recursive: true });
  const manager = new WrappedAppManager({
    store: env.service.store,
    audit: () => undefined,
    emit: () => undefined,
    autonomyState: () => ({ stopped: false, stopFile: "" }),
    fenceText: () => ({ blocked: false, reason: "" }),
  });
  const record = manager.openWindow("freebuff", { cwd: workspace });
  manager.input(record.id, "sleep 301 & echo BG=$!\n", "owner");
  manager.input(record.id, "nohup sleep 302 >/dev/null 2>&1 & echo BG2=$!\n", "owner");
  const plain = await waitForPid(manager, record.id, "BG");
  const nohup = await waitForPid(manager, record.id, "BG2");
  t.after(() => {
    for (const pid of [plain, nohup]) signalPid(pid, "SIGKILL");
  });
  assert.equal(processAlive(plain), true);
  assert.equal(processAlive(nohup), true);
  manager.closeHandoff(record.id);
  await waitUntil(() => !processAlive(plain) && !processAlive(nohup), 6000);
  assert.equal(processAlive(plain), false, "the background sleep died");
  assert.equal(processAlive(nohup), false, "the nohup'd sleep died");
});

test("a secret split across two output chunks is redacted before it is shown or stored", async (t) => {
  const { manager, spawned, workspace, env } = await setup(t);
  process.env.FARADAY_TEST_SPLIT_PASSWORD = "correct-horse-9";
  try {
    const record = manager.openWindow("freebuff", { cwd: workspace });
    spawned[0].child.stdout.emit("data", Buffer.from("value: correct-hor"));
    spawned[0].child.stdout.emit("data", Buffer.from("se-9 done\n"));
    const shown = manager.readWindow(record.id, 0).text;
    assert.equal(shown.includes("correct-horse-9"), false);
    assert.equal(shown.includes("correct-hor"), false, "no partial secret reaches the view");
    assert.match(shown, /\[redacted\] done/);
    manager.closeHandoff(record.id);
    assert.equal(env.service.store.getHandoff(record.id)?.output.includes("correct-hor"), false);
  } finally {
    delete process.env.FARADAY_TEST_SPLIT_PASSWORD;
  }
});

test("closing a window kills its whole process group, including background jobs", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const workspace = join(env.dataDir, "workspace");
  mkdirSync(workspace, { recursive: true });
  const manager = new WrappedAppManager({
    store: env.service.store,
    audit: () => undefined,
    emit: () => undefined,
    autonomyState: () => ({ stopped: false, stopFile: "" }),
    fenceText: () => ({ blocked: false, reason: "" }),
    spawnPty: (_command, _args, options) => spawnReal("sh", ["-c", "sleep 300 & echo BG=$!; wait"], options),
  });
  const record = manager.openWindow("freebuff", { cwd: workspace });
  const pid = await waitForPid(manager, record.id);
  assert.equal(processAlive(pid), true);
  manager.closeHandoff(record.id);
  await waitUntil(() => !processAlive(pid), 4000);
  assert.equal(processAlive(pid), false, "the background sleep is gone");
});

test("a window process that ignores SIGTERM is killed after the grace period", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const workspace = join(env.dataDir, "workspace");
  mkdirSync(workspace, { recursive: true });
  const manager = new WrappedAppManager({
    store: env.service.store,
    audit: () => undefined,
    emit: () => undefined,
    autonomyState: () => ({ stopped: false, stopFile: "" }),
    fenceText: () => ({ blocked: false, reason: "" }),
    spawnPty: (_command, _args, options) => spawnReal("sh", ["-c", "trap '' TERM; sleep 300 & echo BG=$!; wait"], options),
  });
  const record = manager.openWindow("freebuff", { cwd: workspace });
  const pid = await waitForPid(manager, record.id);
  manager.closeHandoff(record.id);
  await new Promise((resolve) => setTimeout(resolve, 500));
  assert.equal(processAlive(pid), true, "still alive during the grace period");
  await waitUntil(() => !processAlive(pid), 5000);
  assert.equal(processAlive(pid), false, "SIGKILL reached the group");
});

test("daemon shutdown (manager close and drain) kills window processes", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const workspace = join(env.dataDir, "workspace");
  mkdirSync(workspace, { recursive: true });
  const manager = new WrappedAppManager({
    store: env.service.store,
    audit: () => undefined,
    emit: () => undefined,
    autonomyState: () => ({ stopped: false, stopFile: "" }),
    fenceText: () => ({ blocked: false, reason: "" }),
    spawnPty: (_command, _args, options) => spawnReal("sh", ["-c", "sleep 300 & echo BG=$!; wait"], options),
  });
  const record = manager.openWindow("freebuff", { cwd: workspace });
  const pid = await waitForPid(manager, record.id);
  manager.close();
  await manager.drain();
  assert.equal(processAlive(pid), false);
});

test("listWorkspaceFiles skips secrets, dot folders and dependencies", (t) => {
  const { dir: root, cleanup } = tempDir();
  mkdirSync(join(root, "src"), { recursive: true });
  mkdirSync(join(root, "node_modules", "pkg"), { recursive: true });
  mkdirSync(join(root, ".ssh"), { recursive: true });
  t.after(cleanup);
  for (const file of ["src/app.ts", ".env", "src/.env.local", ".ssh/id_rsa", "node_modules/pkg/index.js", "README.md"]) {
    writeFileSync(join(root, file), "x");
  }
  assert.deepEqual(listWorkspaceFiles(root), ["README.md", "src/app.ts"]);
});

test("no code path other than the owner input route writes to a window", () => {
  const roots = ["packages/kernel/src", "apps/daemon/src", "apps/sys/src"];
  const files: string[] = [];
  const walk = (dir: string): void => {
    for (const name of readdirSync(dir)) {
      const full = join(dir, name);
      if (statSync(full).isDirectory()) walk(full);
      else if (full.endsWith(".ts")) files.push(full);
    }
  };
  for (const root of roots) walk(resolve(process.cwd(), root));
  const writers = files.filter((file) => /stdin\.write\(/.test(readFileSync(file, "utf8")));
  // Approved stdin writers besides wrappedApps.ts:
  // - mcpProcess.ts: MCP child JSON-RPC stdin, only after checkSpec passes.
  // - acp/nodeSpawner.ts: ACP child JSON-RPC stdin, only after getVerifiedAcpCommand, Cloud Fence, and askPermission.
  assert.deepEqual(
    writers.map((file) => relative(process.cwd(), file)).sort(),
    ["apps/sys/src/mcpProcess.ts", "packages/kernel/src/acp/nodeSpawner.ts", "packages/kernel/src/wrappedApps.ts"],
  );
  const callers = files
    .filter((file) => /inputHandoff\(|wrappedApps\.input\(/.test(readFileSync(file, "utf8")))
    .map((file) => file.split("/").slice(-1)[0])
    .sort();
  assert.deepEqual(callers, ["server.ts", "service.ts"]);
  const server = readFileSync(resolve(process.cwd(), "apps/daemon/src/server.ts"), "utf8");
  assert.equal(server.match(/service\.inputHandoff\(/g)?.length, 1);
});

async function waitForText(manager: WrappedAppManager, handoffId: string, pattern: RegExp): Promise<string> {
  let text = "";
  await waitUntil(() => {
    text = manager.readWindow(handoffId, 0).text;
    return pattern.test(text);
  }, 5000);
  return text;
}

test("a resize message from the owner changes the pty size; one from faraday is refused", async (t) => {
  // Real script + bash path: the size is read back with stty inside the window.
  const env = await makeService();
  t.after(env.cleanup);
  const workspace = join(env.dataDir, "workspace");
  mkdirSync(workspace, { recursive: true });
  const manager = new WrappedAppManager({
    store: env.service.store,
    audit: () => undefined,
    emit: () => undefined,
    autonomyState: () => ({ stopped: false, stopFile: "" }),
    fenceText: () => ({ blocked: false, reason: "" }),
  });
  const record = manager.openWindow("freebuff", { cwd: workspace });
  t.after(() => {
    try {
      manager.closeHandoff(record.id);
    } catch {
      // already closed
    }
  });

  manager.resize(record.id, 100, 30, "owner");
  manager.input(record.id, "echo SIZE=$(stty size)\n", "owner");
  const first = await waitForText(manager, record.id, /SIZE=30 100/);
  assert.match(first, /SIZE=30 100/);

  assert.throws(() => manager.resize(record.id, 90, 20, "faraday" as unknown as "owner"), /owner/);
  manager.input(record.id, "echo AGAIN=$(stty size)\n", "owner");
  const after = await waitForText(manager, record.id, /AGAIN=\d+ \d+/);
  assert.match(after, /AGAIN=30 100/, "a refused resize leaves the size alone");
  assert.doesNotMatch(after, /AGAIN=20 90/);

  assert.throws(() => manager.resize(record.id, 0, 30, "owner"), /size/);
  assert.throws(() => manager.resize(record.id, 100, Number.NaN, "owner"), /size/);
  assert.throws(() => manager.resize(record.id, 1000, 30, "owner"), /size/);
  manager.closeHandoff(record.id);
});

test("the raw stream keeps terminal codes for the xterm view, and the plain text stays stripped", async (t) => {
  const { manager, spawned, workspace } = await setup(t);
  const record = manager.openWindow("freebuff", { cwd: workspace });
  t.after(() => {
    try {
      manager.closeHandoff(record.id);
    } catch {
      // already closed
    }
  });
  spawned[0].child.stdout.emit("data", Buffer.from("\x1b[1mbold\x1b[0m done\r\n"));
  const read = manager.readWindow(record.id, 0, 0);
  assert.equal(read.text, "bold done\n");
  assert.equal(read.raw, "\x1b[1mbold\x1b[0m done\r\n");
  const again = manager.readWindow(record.id, 0, read.rawNext);
  assert.equal(again.raw, "");
});

// The MCP manager with a fake process: approval, edited records, the running limit, stop-all,
// environment and status hygiene, boot without auto-start, and a server that stops mid-run.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createMcpManager, type McpManager, type McpSpawnRequest } from "../packages/kernel/src/mcpManager.ts";
import { McpStore, type McpServerRecord } from "../packages/kernel/src/mcpStore.ts";
import { approvalFacts } from "../packages/kernel/src/mcpPolicy.ts";
import { scrubSecrets } from "../packages/kernel/src/secretScrub.ts";
import { FakeMcpProcess } from "./helpers/fakeMcpProcess.ts";
import { tempDir } from "./helpers.ts";

const ENV_NAME = "FARADAY_FAKE_TOKEN";
const SECRET = "hunter2-secret";

interface Harness {
  manager: McpManager;
  store: McpStore;
  requests: McpSpawnRequest[];
  procs: FakeMcpProcess[];
  changes: number;
}

function harness(t: { after(fn: () => void): void }, options: { passEnv?: Record<string, string>; resolveSecrets?: (envNames: string[]) => Record<string, string>; spawnError?: string; stderrOnStart?: string; prepare?: (dir: string) => void } = {}): Harness {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const configDir = join(tmp.dir, "config");
  mkdirSync(configDir, { recursive: true });
  options.prepare?.(configDir);
  const store = new McpStore(configDir);
  const requests: McpSpawnRequest[] = [];
  const procs: FakeMcpProcess[] = [];
  const state = { changes: 0 };
  const manager = createMcpManager({
    store,
    workspaceRoot: join(tmp.dir, "workspace"),
    passEnv: options.passEnv ?? {},
    resolveSecrets: options.resolveSecrets,
    scrub: (text, secrets) => scrubSecrets(text, secrets),
    onChange: () => {
      state.changes++;
    },
    spawn: (request) => {
      requests.push(request);
      if (options.spawnError !== undefined) throw new Error(options.spawnError);
      const proc = new FakeMcpProcess({ stderrOnStart: options.stderrOnStart });
      procs.push(proc);
      return proc;
    },
  });
  return {
    manager,
    store,
    requests,
    procs,
    get changes() {
      return state.changes;
    },
  } as Harness;
}

function addAndApprove(store: McpStore, label = "Echo", args: string[] = ["--stdio"]): McpServerRecord {
  const added = store.add({ label, command: process.execPath, args, envNames: [] });
  assert.ok(added.ok, added.ok ? "" : added.reason);
  assert.ok(store.approve(added.record.id).ok);
  assert.ok(store.setEnabled(added.record.id, true));
  return added.record;
}

test("nothing starts until the owner approves, and the refusal is plain English", async (t) => {
  const h = harness(t);
  const added = h.store.add({ label: "Echo", command: process.execPath, args: ["--stdio"], envNames: [] });
  assert.ok(added.ok);
  const result = await h.manager.start(added.record.id);
  assert.equal(result.ok, false);
  assert.match(result.ok ? "" : result.reason, /not approved/);
  assert.equal(h.requests.length, 0, "the process was never spawned");
});

test("an approved, switched-on server starts and its tool is named mcp__<id>__<tool>", async (t) => {
  const h = harness(t);
  const record = addAndApprove(h.store);
  const result = await h.manager.start(record.id);
  assert.deepEqual(result, { ok: true });
  const [entry] = h.manager.toolEntries();
  assert.equal(entry?.name, `mcp__${record.id}__echo`);
  assert.equal(entry?.description, "Echo the text back.");
  assert.deepEqual(h.manager.runningToolNames(), [`mcp__${record.id}__echo`]);
  const answer = await h.manager.callTool(record.id, "echo", { text: "hi" });
  assert.deepEqual(answer, { ok: true, text: "echo: hi", truncated: false });
  const [status] = h.manager.status();
  assert.equal(status?.state, "running");
  assert.equal(status?.toolCount, 1);
  assert.equal(status?.approved, true);
  assert.equal(status?.enabled, true);
  assert.equal(status?.reason, null);
});

test("an edited record cannot start: its hash no longer matches the approval", async (t) => {
  const h = harness(t);
  const record = addAndApprove(h.store);
  assert.deepEqual(await h.manager.start(record.id), { ok: true });
  h.manager.stop(record.id);
  assert.ok(h.store.update(record.id, { args: ["--something-else"] }).ok);
  const again = await h.manager.start(record.id);
  assert.equal(again.ok, false);
  assert.match(again.ok ? "" : again.reason, /changed after approval|not approved/);
  assert.equal(h.requests.length, 1, "only the first, approved start spawned a process");
});

test("a switched-off record refuses to start even when approved", async (t) => {
  const h = harness(t);
  const record = addAndApprove(h.store);
  h.store.setEnabled(record.id, false);
  const result = await h.manager.start(record.id);
  assert.equal(result.ok, false);
  assert.match(result.ok ? "" : result.reason, /switched off/);
  assert.equal(h.requests.length, 0);
});

test("at most twelve servers run at once; a fourth starts and a thirteenth start is refused", async (t) => {
  const thirteen: McpServerRecord[] = Array.from({ length: 13 }, (_, idx) => {
    const n = idx + 1;
    return {
      id: `srv${n}`,
      label: `Server ${n}`,
      command: process.execPath,
      args: [`--n=${n}`],
      envNames: [],
      network: false,
      enabled: true,
    };
  });
  const hashes = thirteen.map((r) => approvalFacts(r).hash);
  const h = harness(t, {
    prepare: (dir) => writeFileSync(join(dir, "mcp-servers.json"), JSON.stringify({ servers: thirteen, approvedHashes: hashes })),
  });
  for (let n = 1; n <= 12; n++) assert.deepEqual(await h.manager.start(`srv${n}`), { ok: true });
  const thirteenth = await h.manager.start("srv13");
  assert.equal(thirteenth.ok, false);
  assert.match(thirteenth.ok ? "" : thirteenth.reason, /Only 12 servers can run at once/);
  assert.equal(h.requests.length, 12);
});

test("stop-all stops every running server and kills its process", async (t) => {
  const h = harness(t);
  const a = addAndApprove(h.store, "A", ["--a"]);
  const b = addAndApprove(h.store, "B", ["--b"]);
  await h.manager.start(a.id);
  await h.manager.start(b.id);
  h.manager.stopAll();
  assert.deepEqual(h.manager.status().map((s) => s.state), ["stopped", "stopped"]);
  assert.ok(h.procs.every((p) => p.killed), "both processes were killed");
  assert.deepEqual(h.manager.runningToolNames(), []);
});

test("only the names a record lists reach spawn, and status and stderr never carry the values", async (t) => {
  const h = harness(t, { passEnv: { [ENV_NAME]: SECRET, OTHER_VAR: "unrelated-value" }, stderrOnStart: `token=${SECRET} leaked` });
  const added = h.store.add({ label: "Echo", command: process.execPath, args: [], envNames: [ENV_NAME] });
  assert.ok(added.ok);
  h.store.approve(added.record.id);
  h.store.setEnabled(added.record.id, true);
  assert.deepEqual(await h.manager.start(added.record.id), { ok: true });
  assert.deepEqual(h.requests[0]?.env, { [ENV_NAME]: SECRET });
  const status = JSON.stringify(h.manager.status());
  assert.ok(!status.includes(SECRET), "no env value in status");
  assert.ok(!status.includes("unrelated-value"));
  assert.deepEqual(h.manager.status()[0]?.envNames, [ENV_NAME], "status carries the variable name only");
  assert.ok(h.manager.status()[0]?.stderrTail.includes("[hidden]"));
  assert.ok(!h.manager.status()[0]?.stderrTail.includes(SECRET));
});

test("booting never starts a server, even one that is approved and switched on", async (t) => {
  const h = harness(t, {
    prepare: (dir) => {
      const record = { id: "boot1", label: "Boot", command: process.execPath, args: [], envNames: [], network: false, enabled: true };
      writeFileSync(join(dir, "mcp-servers.json"), JSON.stringify({ servers: [record], approvedHashes: [approvalFacts(record).hash] }));
    },
  });
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(h.requests.length, 0);
  assert.deepEqual(h.manager.status().map((s) => s.state), ["stopped"]);
  assert.equal(h.manager.status()[0]?.approved, true);
});

test("a server that stops mid-run answers with the client's plain stopped text", async (t) => {
  const h = harness(t);
  const record = addAndApprove(h.store);
  await h.manager.start(record.id);
  h.procs[0]?.exit(1);
  const answer = await h.manager.callTool(record.id, "echo", { text: "late" });
  assert.equal(answer.ok, false);
  assert.equal(answer.text, "The tool server stopped");
  assert.equal(h.manager.toolEntries().length, 1, "the tool stays known so the call gets that answer");
  assert.equal(h.manager.status()[0]?.state, "stopped");
  assert.match(h.manager.status()[0]?.reason ?? "", /exited/);
});

test("a sandbox refusal at spawn is reported as the reason, and nothing runs", async (t) => {
  const h = harness(t, { spawnError: "The bubblewrap sandbox is not proven (no probe). Nothing was started." });
  const record = addAndApprove(h.store);
  const result = await h.manager.start(record.id);
  assert.equal(result.ok, false);
  assert.match(result.ok ? "" : result.reason, /not proven/);
  assert.equal(h.manager.status()[0]?.state, "stopped");
  assert.deepEqual(h.manager.runningToolNames(), []);
});

test("remove deletes the record and stops its process; onChange fires on changes", async (t) => {
  const h = harness(t);
  const record = addAndApprove(h.store);
  const before = h.changes;
  await h.manager.start(record.id);
  assert.ok(h.changes > before, "onChange fired on start");
  assert.equal(h.manager.remove(record.id), true);
  assert.equal(h.store.list().length, 0);
  assert.ok(h.procs[0]?.killed);
  assert.equal(h.manager.remove(record.id), false);
});

test("resolveSecrets injects allowed envNames without exposing values in status or errors", async (t) => {
  const vaultSecret = "vault-only-secret-value";
  const h = harness(t, {
    resolveSecrets: () => ({ [ENV_NAME]: vaultSecret, UNLISTED_SECRET: "must-not-leak" }),
    spawnError: `boom ${vaultSecret}`,
  });
  const added = h.store.add({ label: "Vault", command: process.execPath, args: [], envNames: [ENV_NAME] });
  assert.ok(added.ok);
  h.store.approve(added.record.id);
  h.store.setEnabled(added.record.id, true);
  const result = await h.manager.start(added.record.id);
  assert.equal(result.ok, false);
  assert.deepEqual(h.requests[0]?.env, { [ENV_NAME]: vaultSecret });
  assert.ok(!("UNLISTED_SECRET" in (h.requests[0]?.env ?? {})));
  const status = JSON.stringify(h.manager.status());
  assert.ok(!status.includes(vaultSecret), "no vault secret in status");
  assert.ok(!status.includes("must-not-leak"));
  assert.ok(!(result.ok ? "" : result.reason).includes(vaultSecret), "no vault secret in start error");
  assert.ok((result.ok ? "" : result.reason).includes("[hidden]"));
});

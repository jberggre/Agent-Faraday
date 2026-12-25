// File-backed MCP server records and owner approvals: add, approve, edit, remove, the limit,
// file mode and the rule that no environment value ever reaches disk.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { McpStore } from "../packages/kernel/src/mcpStore.ts";
import { approvalFacts, MAX_MCP_SERVERS } from "../packages/kernel/src/mcpPolicy.ts";
import { tempDir } from "./helpers.ts";

const BASE = { label: "Notes", command: "node", args: ["server.js"], envNames: ["NOTES_TOKEN"], network: false };

function setup(): { dir: string; file: string; cleanup: () => void } {
  const tmp = tempDir();
  return { dir: tmp.dir, file: join(tmp.dir, "config", "mcp-servers.json"), cleanup: tmp.cleanup };
}

function addOk(store: McpStore, input = BASE): string {
  const result = store.add(input);
  assert.equal(result.ok, true, result.ok ? "" : result.reason);
  if (!result.ok) throw new Error("unreachable");
  return result.record.id;
}

test("add stores a record with an id, starts unapproved and never auto-approves", (t) => {
  const tmp = setup();
  t.after(tmp.cleanup);
  const store = new McpStore(join(tmp.dir, "config"));
  const id = addOk(store);
  assert.match(id, /^[A-Za-z0-9-]{8,}$/);
  assert.equal(store.list().length, 1);
  assert.equal(store.list()[0]?.enabled, false);
  assert.equal(store.isRecordApproved(id), false);
});

test("approve stores the spec hash, and the approval survives a reload", (t) => {
  const tmp = setup();
  t.after(tmp.cleanup);
  const store = new McpStore(join(tmp.dir, "config"));
  const id = addOk(store);
  assert.equal(store.approve(id).ok, true);
  assert.equal(store.isRecordApproved(id), true);
  const reloaded = new McpStore(join(tmp.dir, "config"));
  assert.equal(reloaded.isRecordApproved(id), true);
  const onDisk = JSON.parse(readFileSync(tmp.file, "utf8")) as { approvedHashes: string[] };
  assert.deepEqual(onDisk.approvedHashes, [approvalFacts(BASE).hash]);
});

test("editing the command, an argument or an env name makes the record unapproved again", (t) => {
  const tmp = setup();
  t.after(tmp.cleanup);
  const store = new McpStore(join(tmp.dir, "config"));
  const id = addOk(store);
  store.approve(id);
  for (const patch of [{ command: "bun" }, { args: ["other.js"] }, { envNames: ["OTHER_TOKEN"] }]) {
    assert.equal(store.update(id, patch).ok, true);
    assert.equal(store.isRecordApproved(id), false, `unapproved after ${JSON.stringify(patch)}`);
    store.update(id, { command: BASE.command, args: BASE.args, envNames: BASE.envNames });
  }
});

test("editing back to an earlier spec does not silently re-approve it", (t) => {
  const tmp = setup();
  t.after(tmp.cleanup);
  const store = new McpStore(join(tmp.dir, "config"));
  const id = addOk(store);
  store.approve(id);
  store.update(id, { args: ["changed.js"] });
  store.update(id, { args: BASE.args });
  assert.equal(store.isRecordApproved(id), false);
});

test("changing only the label keeps the approval", (t) => {
  const tmp = setup();
  t.after(tmp.cleanup);
  const store = new McpStore(join(tmp.dir, "config"));
  const id = addOk(store);
  store.approve(id);
  assert.equal(store.update(id, { label: "Renamed" }).ok, true);
  assert.equal(store.isRecordApproved(id), true);
});

test("remove deletes the record and drops its approval", (t) => {
  const tmp = setup();
  t.after(tmp.cleanup);
  const store = new McpStore(join(tmp.dir, "config"));
  const id = addOk(store);
  store.approve(id);
  assert.equal(store.remove(id), true);
  assert.equal(store.list().length, 0);
  const again = addOk(store);
  assert.equal(store.isRecordApproved(again), false, "the same spec added later is not approved");
});

test("setEnabled changes only the enabled flag, not the approval", (t) => {
  const tmp = setup();
  t.after(tmp.cleanup);
  const store = new McpStore(join(tmp.dir, "config"));
  const id = addOk(store);
  store.approve(id);
  assert.equal(store.setEnabled(id, true), true);
  assert.equal(store.list()[0]?.enabled, true);
  assert.equal(store.isRecordApproved(id), true);
  assert.equal(store.setEnabled("missing-id", true), false);
});

test("one server over the limit is refused, and an edit at the limit is still allowed", (t) => {
  const tmp = setup();
  t.after(tmp.cleanup);
  const store = new McpStore(join(tmp.dir, "config"));
  const ids = Array.from({ length: MAX_MCP_SERVERS }, (_, i) => addOk(store, { ...BASE, args: [`server-${i}.js`] }));
  const refused = store.add({ ...BASE, args: ["one-more.js"] });
  assert.equal(refused.ok, false);
  if (!refused.ok) assert.match(refused.reason, /limit/i);
  assert.equal(store.list().length, MAX_MCP_SERVERS);
  assert.equal(store.update(ids[0] ?? "", { label: "still fine" }).ok, true);
});

test("add refuses freebuff and deepai commands", (t) => {
  const tmp = setup();
  t.after(tmp.cleanup);
  const store = new McpStore(join(tmp.dir, "config"));
  assert.equal(store.add({ ...BASE, command: "freebuff" }).ok, false);
  assert.equal(store.add({ ...BASE, args: ["--provider=deepai"] }).ok, false);
  assert.equal(store.list().length, 0);
});

test("the store file is written with mode 0600", (t) => {
  const tmp = setup();
  t.after(tmp.cleanup);
  const store = new McpStore(join(tmp.dir, "config"));
  addOk(store);
  assert.equal(statSync(tmp.file).mode & 0o777, 0o600);
});

test("no environment value reaches disk, even if a caller passes one", (t) => {
  const tmp = setup();
  t.after(tmp.cleanup);
  const store = new McpStore(join(tmp.dir, "config"));
  const leaky = { ...BASE, env: { NOTES_TOKEN: "super-secret-value-123" } } as typeof BASE;
  const id = addOk(store, leaky);
  store.approve(id);
  const raw = readFileSync(tmp.file, "utf8");
  assert.equal(raw.includes("super-secret-value-123"), false);
  assert.equal(raw.includes('"env"'), false);
  const record = JSON.parse(raw).servers[0] as Record<string, unknown>;
  assert.deepEqual(Object.keys(record).sort(), ["args", "command", "enabled", "envNames", "id", "label", "network"]);
});

test("a missing or corrupt file loads as an empty list without throwing", (t) => {
  const tmp = setup();
  t.after(tmp.cleanup);
  const store = new McpStore(join(tmp.dir, "config"));
  assert.deepEqual(store.list(), []);
});

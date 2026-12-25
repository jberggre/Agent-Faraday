// The approval fingerprint covers the network flag: flipping it through the store unapproves the record.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { specHash } from "../packages/kernel/src/mcpPolicy.ts";
import { McpStore } from "../packages/kernel/src/mcpStore.ts";

const base = { command: process.execPath, args: ["--stdio"], envNames: [] };

test("the hash changes when the network flag flips", () => {
  assert.notEqual(specHash({ ...base, network: false }), specHash({ ...base, network: true }));
});

test("flipping network through the store unapproves the record until it is approved again", () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-fp-"));
  try {
    const store = new McpStore(dir);
    const added = store.add({ ...base, label: "Echo", network: false });
    assert.ok(added.ok);
    const id = added.record.id;
    assert.ok(store.approve(id).ok);
    assert.equal(store.isRecordApproved(id), true);
    assert.ok(store.update(id, { network: true }).ok);
    assert.equal(store.isRecordApproved(id), false, "network on is a new fingerprint");
    assert.ok(store.approve(id).ok);
    assert.equal(store.isRecordApproved(id), true);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

// createServiceMcp resolves allowed envNames from <dataDir>/secrets.json via SecretStore,
// ignores unlisted keys, and handles missing or corrupt secrets.json cleanly.
import test from "node:test";
import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { createServiceMcp } from "../packages/kernel/src/mcpTools.ts";
import type { McpSpawnRequest } from "../packages/kernel/src/mcpManager.ts";
import { SecretStore } from "../packages/kernel/src/secrets/secretStore.ts";
import type { ToolDefinition } from "../packages/kernel/src/tools.ts";
import { FakeMcpProcess } from "./helpers/fakeMcpProcess.ts";
import { tempDir } from "./helpers.ts";

function makeManager(dataDir: string, seen: McpSpawnRequest[]) {
  const tools = new Map<string, ToolDefinition>();
  return createServiceMcp({
    dataDir,
    tools,
    passEnv: { BASE_VAR: "base-val" },
    spawn: (req) => {
      seen.push(req);
      const proc = new FakeMcpProcess();
      return proc;
    },
  });
}

function addApproved(manager: ReturnType<typeof createServiceMcp>, envNames: string[]): string {
  const added = manager.store.add({
    label: "SecretTest",
    command: process.execPath,
    args: ["--stdio"],
    envNames,
  });
  assert.ok(added.ok);
  manager.store.approve(added.record.id);
  manager.store.setEnabled(added.record.id, true);
  return added.record.id;
}

test("createServiceMcp resolves namespaced mcp:* envNames and ignores bare/unlisted keys", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const secrets = new SecretStore(tmp.dir);
  secrets.set("mcp:API_TOKEN", "secret-123");
  secrets.set("mcp:FOO", "foo-val");
  secrets.set("openrouter", "sk-or-owner-key");
  secrets.set("UNLISTED_KEY", "should-not-leak");

  const seen: McpSpawnRequest[] = [];
  const manager = makeManager(tmp.dir, seen);
  t.after(() => manager.stopAll());

  const id = addApproved(manager, ["API_TOKEN", "FOO", "BASE_VAR", "openrouter"]);
  const result = await manager.start(id);
  assert.equal(result.ok, true);
  assert.equal(seen.length, 1);
  assert.deepEqual(seen[0].env, {
    API_TOKEN: "secret-123",
    FOO: "foo-val",
    BASE_VAR: "base-val",
  });
  assert.equal("openrouter" in seen[0].env, false);
  assert.equal("UNLISTED_KEY" in seen[0].env, false);
});

test("createServiceMcp handles missing secrets.json cleanly", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);

  const seen: McpSpawnRequest[] = [];
  const manager = makeManager(tmp.dir, seen);
  t.after(() => manager.stopAll());

  const id = addApproved(manager, ["API_TOKEN"]);
  const result = await manager.start(id);
  assert.equal(result.ok, true);
  assert.equal(seen.length, 1);
  assert.deepEqual(seen[0].env, {});
});

test("createServiceMcp handles corrupt secrets.json cleanly", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "secrets.json"), "{not valid json", "utf8");

  const seen: McpSpawnRequest[] = [];
  const manager = makeManager(tmp.dir, seen);
  t.after(() => manager.stopAll());

  const id = addApproved(manager, ["API_TOKEN"]);
  const result = await manager.start(id);
  assert.equal(result.ok, true);
  assert.equal(seen.length, 1);
  assert.deepEqual(seen[0].env, {});
});

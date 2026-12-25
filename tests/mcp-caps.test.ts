// A server can offer at most 20 tools, and each description reaches the model at most 300 characters.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { join } from "node:path";
import { createMcpManager } from "../packages/kernel/src/mcpManager.ts";
import { McpStore } from "../packages/kernel/src/mcpStore.ts";
import { FakeMcpProcess } from "./helpers/fakeMcpProcess.ts";

test("a server offers at most 20 tools, with descriptions capped at 300 characters", async () => {
  const dir = mkdtempSync(join("/var/tmp", "faraday-caps-"));
  try {
    const store = new McpStore(join(dir, "config"));
    const added = store.add({ label: "Many", command: process.execPath, args: ["--stdio"], envNames: [] });
    assert.ok(added.ok);
    store.approve(added.record.id);
    store.setEnabled(added.record.id, true);
    const tools = Array.from({ length: 25 }, (_, n) => ({
      name: `tool${n}`,
      description: n === 0 ? "x".repeat(1000) : `short ${n}`,
      inputSchema: { type: "object" },
    }));
    const manager = createMcpManager({
      store,
      workspaceRoot: join(dir, "ws"),
      passEnv: {},
      scrub: (text) => text,
      spawn: () => new FakeMcpProcess({ tools }),
    });
    assert.deepEqual(await manager.start(added.record.id), { ok: true });
    const entries = manager.toolEntries();
    assert.equal(entries.length, 20, "no more than 20 tools");
    assert.ok(entries.every((entry) => entry.description.length <= 300), "every description is at most 300 characters");
    assert.equal(entries[0]?.description.length, 300);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

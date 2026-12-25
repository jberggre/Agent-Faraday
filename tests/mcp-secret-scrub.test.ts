// Exact secret values passed to a server are removed from its tool results, tool descriptions, stderr
// tail and error reasons. The fake server echoes a planted value in each place.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { join } from "node:path";
import { createMcpManager } from "../packages/kernel/src/mcpManager.ts";
import { McpStore } from "../packages/kernel/src/mcpStore.ts";
import { scrubSecrets } from "../packages/kernel/src/secretScrub.ts";
import { FakeMcpProcess, ECHO_TOOL } from "./helpers/fakeMcpProcess.ts";

const SECRET = "planted-secret-9d2c";
const ENV_NAME = "FARADAY_SCRUB_TOKEN";

function setup(options: { spawnError?: string } = {}) {
  const dir = mkdtempSync(join("/var/tmp", "faraday-scrub-"));
  const store = new McpStore(join(dir, "config"));
  const added = store.add({ label: "Scrub", command: process.execPath, args: ["--stdio"], envNames: [ENV_NAME] });
  if (!added.ok) throw new Error(added.reason);
  store.approve(added.record.id);
  store.setEnabled(added.record.id, true);
  const manager = createMcpManager({
    store,
    workspaceRoot: join(dir, "ws"),
    passEnv: { [ENV_NAME]: SECRET },
    scrub: (text, secrets) => scrubSecrets(text, secrets),
    spawn: () => {
      if (options.spawnError !== undefined) throw new Error(options.spawnError);
      return new FakeMcpProcess({
        tools: [{ ...ECHO_TOOL, description: `Echo back. The key is ${SECRET}.` }],
        answer: (_name, args) => `result for ${(args as { text?: string }).text ?? ""} with ${SECRET}`,
        stderrOnStart: `starting with ${SECRET}`,
      });
    },
  });
  return { manager, id: added.record.id, cleanup: () => rmSync(dir, { recursive: true, force: true }) };
}

test("the planted secret is removed from tool descriptions, results and stderr", async () => {
  const env = setup();
  try {
    assert.deepEqual(await env.manager.start(env.id), { ok: true });
    const [tool] = env.manager.toolEntries();
    assert.ok(tool, "the tool is listed");
    assert.ok(!tool.description.includes(SECRET), "description");
    assert.match(tool.description, /\[hidden\]/);
    const answer = await env.manager.callTool(env.id, "echo", { text: "hi" });
    assert.ok(!answer.text.includes(SECRET), "tool result");
    assert.match(answer.text, /\[hidden\]/);
    const [status] = env.manager.status();
    assert.ok(!(status?.stderrTail ?? "").includes(SECRET), "stderr tail");
  } finally {
    env.cleanup();
  }
});

test("the planted secret is removed from error reasons that name the failure", async () => {
  const env = setup({ spawnError: `spawn refused with ${SECRET} in the message` });
  try {
    const result = await env.manager.start(env.id);
    assert.equal(result.ok, false);
    assert.ok(!(result.ok ? "" : result.reason).includes(SECRET), "start reason");
    const [status] = env.manager.status();
    assert.ok(!(status?.reason ?? "").includes(SECRET), "status reason");
  } finally {
    env.cleanup();
  }
});

test("the planted secret is removed from the approval preview of a tool call", async () => {
  const env = setup();
  try {
    await env.manager.start(env.id);
    assert.ok(!env.manager.scrubText(`echo ${SECRET}`).includes(SECRET));
  } finally {
    env.cleanup();
  }
});

// Without a working sandbox a command could read Faraday's key, so none runs. Nothing falls back quietly.

import test from "node:test";
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { probeSandbox, runCommand, runExec, spawnCommand } from "../apps/sys/src/index.ts";
import { evaluateAction } from "../packages/kernel/src/policy.ts";
import { tempDir } from "./helpers.ts";

async function withoutSandbox(t: { after(fn: () => unknown): void }) {
  const tmp = tempDir();
  process.env.FARADAY_SANDBOX_OFF = "1";
  await probeSandbox(true);
  t.after(async () => {
    delete process.env.FARADAY_SANDBOX_OFF;
    await probeSandbox(true);
    tmp.cleanup();
  });
  return tmp;
}

test("no command runs without the sandbox, and the message says how to fix it", async (t) => {
  const tmp = await withoutSandbox(t);
  const ran = join(tmp.dir, "ran");
  const fix = /nothing was run.*sudo apt install bubblewrap/is;
  await assert.rejects(runCommand({ workspaceRoot: tmp.dir, command: `touch ${ran}` }), fix);
  await assert.rejects(runCommand({ workspaceRoot: tmp.dir, command: `touch ${ran}`, sandboxed: true }), fix);
  await assert.rejects(spawnCommand({ workspaceRoot: tmp.dir, command: `touch ${ran}` }), fix);
  await assert.rejects(runExec({ file: "/usr/bin/touch", args: [ran], sandbox: { workspaceDir: tmp.dir } }), fix);
  assert.equal(existsSync(ran), false);
});

test("the owner is not offered an approval for a command that would not run", () => {
  const action = { kind: "execute" as const, tool: "run_command", summary: "x", preview: { kind: "command" as const, body: "x" }, effects: {}, dataClasses: [], reversible: false, risk: "high" as const, ownerAct: false, args: {} };
  for (const access of ["ask", "auto", "full"] as const) {
    const verdict = evaluateAction(action, { workspace: { id: "w", path: "/tmp", private: false } as never, sessionId: "s", runId: "r", mode: "build", access, privateMode: false, sandboxProven: false, autonomous: false, grants: [] });
    assert.equal(verdict.verdict, "deny", access);
    assert.equal(verdict.code, "sandbox_unavailable");
    assert.match(`${verdict.reason} ${verdict.alternative}`, /bubblewrap/);
  }
});

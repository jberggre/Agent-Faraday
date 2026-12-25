// Owner terminal: token auth, sandboxed output, workspace write limits,
// audit entries and refusal when bubblewrap is not proven.

import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import type { FaradayServer } from "../apps/daemon/src/server.ts";
import { runCommand, runSandboxedCommand, SandboxUnavailableError, spawnCommand } from "../apps/sys/src/index.ts";
import { tempDir } from "./helpers.ts";

test("owner terminal: 401 without token, sandboxed output, no writes outside the workspace, audited", async (t) => {
  const tmp = tempDir();
  const workspaceDir = join(tmp.dir, "ws");
  mkdirSync(workspaceDir, { recursive: true });
  writeFileSync(join(workspaceDir, "note.txt"), "hello from workspace\n", "utf8");
  const running: FaradayServer = await createFaradayServer({
    dataDir: join(tmp.dir, "data"),
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: "terminal-token-123",
  });
  t.after(async () => {
    const closed = running.close();
    running.server.closeAllConnections?.();
    await closed;
    tmp.cleanup();
  });
  const base = running.url.replace(/\/$/, "");
  const auth = { authorization: "Bearer terminal-token-123", "content-type": "application/json" };

  const added = (await (await fetch(`${base}/api/workspaces`, { method: "POST", headers: auth, body: JSON.stringify({ path: workspaceDir, name: "ws" }) })).json()) as { id: string };
  const url = `${base}/api/workspaces/${added.id}/terminal`;

  // Token check comes first.
  const noToken = await fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ command: "echo hi" }) });
  assert.equal(noToken.status, 401);
  const wrongToken = await fetch(url, { method: "POST", headers: { ...auth, authorization: "Bearer nope" }, body: JSON.stringify({ command: "echo hi" }) });
  assert.equal(wrongToken.status, 401);

  // A simple command runs inside the sandbox and returns its output.
  const simple = await fetch(url, { method: "POST", headers: auth, body: JSON.stringify({ command: "echo terminal-ok && cat note.txt" }) });
  assert.equal(simple.status, 200);
  const simpleBody = (await simple.json()) as { exitCode: number; stdout: string; sandboxed: boolean };
  assert.equal(simpleBody.exitCode, 0);
  assert.equal(simpleBody.sandboxed, true);
  assert.match(simpleBody.stdout, /terminal-ok/);
  assert.match(simpleBody.stdout, /hello from workspace/);

  // Writes outside the workspace must not reach the host.
  const outside = join(tmp.dir, "outside.txt");
  const escape = await fetch(url, { method: "POST", headers: auth, body: JSON.stringify({ command: `echo leak > '${outside}'; echo leak > ../outside2.txt; echo done` }) });
  const escapeBody = (await escape.json()) as { stdout: string };
  assert.match(escapeBody.stdout, /done/);
  assert.equal(existsSync(outside), false);
  assert.equal(existsSync(join(tmp.dir, "outside2.txt")), false);

  // Empty commands are rejected.
  const empty = await fetch(url, { method: "POST", headers: auth, body: JSON.stringify({ command: "   " }) });
  assert.equal(empty.status, 400);

  // Each run lands in the audit log.
  const audit = (await (await fetch(`${base}/api/audit`, { headers: auth })).json()) as Array<{ kind: string }>;
  assert.ok(audit.some((entry) => entry.kind === "terminal.run"));
});

test("owner terminal refuses to run when the sandbox is not proven", async () => {
  const tmp = tempDir();
  try {
    const marker = join(tmp.dir, "marker.txt");
    const unproven = async () => ({ backend: "bwrap-missing", proven: false, detail: "bwrap executable not found", checks: [] });
    await assert.rejects(
      runSandboxedCommand({ workspaceRoot: tmp.dir, command: `touch '${marker}'`, probe: unproven }),
      (error: unknown) => error instanceof SandboxUnavailableError && /Nothing was run/.test(error.message),
    );
    assert.equal(existsSync(marker), false);
  } finally {
    tmp.cleanup();
  }
});

test("owner terminal: sandboxed commands get no parent secrets in their environment", async () => {
  const tmp = tempDir();
  const saved = { FAKE_API_KEY: process.env.FAKE_API_KEY, FARADAY_TOKEN: process.env.FARADAY_TOKEN };
  process.env.FAKE_API_KEY = "sk-fake-test-value";
  process.env.FARADAY_TOKEN = "token-test-value";
  try {
    const result = await runSandboxedCommand({ workspaceRoot: tmp.dir, command: "env" });
    assert.equal(result.exitCode, 0);
    assert.doesNotMatch(result.stdout, /FAKE_API_KEY|sk-fake-test-value/);
    assert.doesNotMatch(result.stdout, /FARADAY_TOKEN|token-test-value/);
    const names = result.stdout.split("\n").map((line) => line.split("=")[0]).filter(Boolean);
    const allowed = new Set(["PATH", "HOME", "LANG", "TERM", "FARADAY_SANDBOXED", "PWD", "SHLVL", "_", "OLDPWD", "USER", "SHELL", "TMPDIR"]);
    assert.deepEqual(names.filter((name) => !allowed.has(name)), []);
  } finally {
    for (const [key, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
    tmp.cleanup();
  }
});

test("agent commands get no parent secrets in their environment (runCommand and spawnCommand)", async () => {
  const tmp = tempDir();
  const saved = { FAKE_API_KEY: process.env.FAKE_API_KEY, FARADAY_TOKEN: process.env.FARADAY_TOKEN };
  process.env.FAKE_API_KEY = "sk-fake-test-value";
  process.env.FARADAY_TOKEN = "token-test-value";
  try {
    const result = await runCommand({ workspaceRoot: tmp.dir, command: "env", sandboxed: false, env: { AGENT_NOTE: "kept" } });
    assert.equal(result.exitCode, 0);
    assert.doesNotMatch(result.stdout, /FAKE_API_KEY|sk-fake-test-value/);
    assert.doesNotMatch(result.stdout, /FARADAY_TOKEN|token-test-value/);
    assert.match(result.stdout, /AGENT_NOTE=kept/);
    assert.match(result.stdout, /FARADAY_SANDBOXED=0/);

    const background = await spawnCommand({ workspaceRoot: tmp.dir, command: "env", sandboxed: false });
    await new Promise<void>((resolveWait) => {
      const poll = setInterval(() => {
        if (!background.isRunning()) {
          clearInterval(poll);
          resolveWait();
        }
      }, 25);
    });
    assert.doesNotMatch(background.logs(), /FAKE_API_KEY|sk-fake-test-value/);
    assert.doesNotMatch(background.logs(), /FARADAY_TOKEN|token-test-value/);
  } finally {
    for (const [key, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
    tmp.cleanup();
  }
});

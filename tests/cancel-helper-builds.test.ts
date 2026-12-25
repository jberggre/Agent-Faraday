import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { runExec } from "../apps/sys/src/index.ts";
import { runHelperTask } from "../packages/kernel/src/orchestrator.ts";
import type { HelperAdapter } from "../packages/kernel/src/helperRegistry.ts";

function makeTempDir(prefix: string): string {
  return mkdtempSync(join(tmpdir(), prefix));
}

function makeFakeAdapter(command: string): HelperAdapter {
  return {
    id: "fake-sleep",
    name: "Fake Sleep Helper",
    family: "test",
    kind: "cli",
    command,
    installHint: "test only",
    jobFit: ["build"],
    strengths: [],
    readOnly: false,
    note: "test only",
    reviewGuard: "copy",
    timeoutMs: 30_000,
    buildArgs: (prompt) => [prompt],
    reviewArgs: (prompt) => [prompt],
  };
}

test("runExec kills a sleeping child immediately when AbortSignal fires", async () => {
  const controller = new AbortController();
  const started = Date.now();
  const timer = setTimeout(() => controller.abort(), 150);
  try {
    const result = await runExec({
      file: "/bin/sh",
      args: ["-c", "sleep 20"],
      timeoutMs: 30_000,
      signal: controller.signal,
    });
    const elapsed = Date.now() - started;
    assert.ok(elapsed < 5_000, `expected quick abort, took ${elapsed} ms`);
    assert.equal(result.timedOut, false);
  } finally {
    clearTimeout(timer);
  }
});

test("runHelperTask returns cancelled immediately when signal is already aborted", async () => {
  const workspace = makeTempDir("faraday-cancel-ws-");
  const dataDir = makeTempDir("faraday-cancel-data-");
  const prevNoSandbox = process.env.FARADAY_NO_HELPER_SANDBOX;
  process.env.FARADAY_NO_HELPER_SANDBOX = "1";
  try {
    writeFileSync(join(workspace, "a.txt"), "before\n", "utf8");
    const controller = new AbortController();
    controller.abort();
    const adapter = makeFakeAdapter("/bin/false");
    const result = await runHelperTask(adapter, {
      prompt: "do nothing",
      mode: "build",
      workspacePath: workspace,
      dataDir,
      signal: controller.signal,
    });
    assert.equal(result.ok, false);
    assert.equal(result.appliedChanges.length, 0);
    assert.match(result.detail ?? "", /cancelled/i);
    assert.equal(readFileSync(join(workspace, "a.txt"), "utf8"), "before\n");
  } finally {
    if (prevNoSandbox === undefined) delete process.env.FARADAY_NO_HELPER_SANDBOX;
    else process.env.FARADAY_NO_HELPER_SANDBOX = prevNoSandbox;
    rmSync(workspace, { recursive: true, force: true });
    rmSync(dataDir, { recursive: true, force: true });
  }
});

test("runHelperTask kills in-flight sleeping helper and skips applyChanges", async () => {
  const workspace = makeTempDir("faraday-cancel-ws-");
  const dataDir = makeTempDir("faraday-cancel-data-");
  const binDir = makeTempDir("faraday-cancel-bin-");
  const prevNoSandbox = process.env.FARADAY_NO_HELPER_SANDBOX;
  process.env.FARADAY_NO_HELPER_SANDBOX = "1";
  try {
    writeFileSync(join(workspace, "a.txt"), "original\n", "utf8");
    const script = join(binDir, "fake-helper.sh");
    writeFileSync(
      script,
      [
        "#!/bin/sh",
        'echo "helper modified" > a.txt',
        'echo "new file" > created.txt',
        "sleep 20",
        "exit 0",
        "",
      ].join("\n"),
      "utf8",
    );
    chmodSync(script, 0o755);

    const controller = new AbortController();
    const started = Date.now();
    const timer = setTimeout(() => controller.abort(), 300);
    try {
      const result = await runHelperTask(makeFakeAdapter(script), {
        prompt: "modify a.txt then sleep",
        mode: "build",
        workspacePath: workspace,
        dataDir,
        timeoutMs: 30_000,
        signal: controller.signal,
      });
      const elapsed = Date.now() - started;
      assert.ok(elapsed < 5_000, `expected quick cancel, took ${elapsed} ms`);
      assert.equal(result.ok, false);
      assert.equal(result.timedOut, false);
      assert.equal(result.appliedChanges.length, 0);
      assert.match(result.detail ?? "", /cancelled/i);
      assert.equal(readFileSync(join(workspace, "a.txt"), "utf8"), "original\n");
      assert.equal(existsSync(join(workspace, "created.txt")), false);
    } finally {
      clearTimeout(timer);
    }
  } finally {
    if (prevNoSandbox === undefined) delete process.env.FARADAY_NO_HELPER_SANDBOX;
    else process.env.FARADAY_NO_HELPER_SANDBOX = prevNoSandbox;
    rmSync(workspace, { recursive: true, force: true });
    rmSync(dataDir, { recursive: true, force: true });
    rmSync(binDir, { recursive: true, force: true });
  }
});

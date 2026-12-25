import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { createFaradayServer } from "../apps/daemon/src/server.ts";

function makeTempDir(prefix: string): string {
  return mkdtempSync(join(tmpdir(), prefix));
}

test("reuses an existing non-empty control.token across server boots", async () => {
  const dataDir = makeTempDir("faraday-token-reuse-");
  try {
    const first = await createFaradayServer({
      dataDir,
      port: 0,
      seedSample: false,
      startScheduler: false,
    });
    const firstToken = first.token;
    assert.ok(firstToken.length > 0);
    await first.close();

    const second = await createFaradayServer({
      dataDir,
      port: 0,
      seedSample: false,
      startScheduler: false,
    });
    try {
      assert.equal(second.token, firstToken);
      assert.equal(readFileSync(join(dataDir, "control.token"), "utf8").trim(), firstToken);
    } finally {
      await second.close();
    }

    const explicit = await createFaradayServer({
      dataDir,
      port: 0,
      token: "explicit-override-token",
      seedSample: false,
      startScheduler: false,
    });
    try {
      assert.equal(explicit.token, "explicit-override-token");
      assert.equal(readFileSync(join(dataDir, "control.token"), "utf8").trim(), "explicit-override-token");
    } finally {
      await explicit.close();
    }
  } finally {
    rmSync(dataDir, { recursive: true, force: true });
  }
});

test("refuses startup when control.json points to an alive PID", async () => {
  const dataDir = makeTempDir("faraday-alive-pid-");
  const child = spawn(process.execPath, ["-e", "setTimeout(() => {}, 30000)"], { stdio: "ignore" });
  try {
    assert.ok(child.pid, "child process should have a PID");
    writeFileSync(
      join(dataDir, "control.json"),
      JSON.stringify({ pid: child.pid, port: 4321, url: "http://127.0.0.1:4321/" }),
    );
    writeFileSync(join(dataDir, "control.token"), "keep-me-token\n");

    await assert.rejects(
      () => createFaradayServer({ dataDir, port: 0, seedSample: false, startScheduler: false }),
      (error: unknown) => {
        assert.ok(error instanceof Error);
        assert.match(error.message, new RegExp(`PID ${child.pid}`));
        assert.match(error.message, /http:\/\/127\.0\.0\.1:4321\//);
        assert.match(error.message, /already using data folder/i);
        return true;
      },
    );
    assert.equal(readFileSync(join(dataDir, "control.token"), "utf8").trim(), "keep-me-token");
  } finally {
    child.kill("SIGKILL");
    await new Promise<void>((resolve) => child.once("exit", () => resolve()));
    rmSync(dataDir, { recursive: true, force: true });
  }
});

test("starts cleanly when control.json points to a dead PID", async () => {
  const dataDir = makeTempDir("faraday-dead-pid-");
  const dead = spawn(process.execPath, ["-e", "process.exit(0)"], { stdio: "ignore" });
  await new Promise<void>((resolve) => dead.once("exit", () => resolve()));
  assert.ok(dead.pid, "exited child should have had a PID");

  try {
    writeFileSync(
      join(dataDir, "control.json"),
      JSON.stringify({ pid: dead.pid, port: 4321, url: "http://127.0.0.1:4321/" }),
    );

    const server = await createFaradayServer({
      dataDir,
      port: 0,
      seedSample: false,
      startScheduler: false,
    });
    try {
      const control = JSON.parse(readFileSync(join(dataDir, "control.json"), "utf8")) as { pid: number };
      assert.equal(control.pid, process.pid);
    } finally {
      await server.close();
    }
    assert.equal(existsSync(join(dataDir, "control.json")), false);
  } finally {
    rmSync(dataDir, { recursive: true, force: true });
  }
});

test("close() leaves control.json intact when another PID owns it", async () => {
  const dataDir = makeTempDir("faraday-other-pid-");
  try {
    const server = await createFaradayServer({
      dataDir,
      port: 0,
      seedSample: false,
      startScheduler: false,
    });
    writeFileSync(
      join(dataDir, "control.json"),
      JSON.stringify({ pid: process.pid + 1, port: 4321, url: "http://127.0.0.1:4321/" }),
    );
    await server.close();
    assert.equal(existsSync(join(dataDir, "control.json")), true);
    const control = JSON.parse(readFileSync(join(dataDir, "control.json"), "utf8")) as { pid: number };
    assert.equal(control.pid, process.pid + 1);
  } finally {
    rmSync(dataDir, { recursive: true, force: true });
  }
});

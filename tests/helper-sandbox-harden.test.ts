import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DATA_DIR_DENY_NAMES, sandboxArgs, sandboxExecArgs } from "../apps/sys/src/index.ts";
import { helperSandbox } from "../packages/kernel/src/orchestrator.ts";
import { createNodeAcpSpawner } from "../packages/kernel/src/acp/nodeSpawner.ts";

function scratch(): string {
  return mkdtempSync(join(tmpdir(), "faraday-harden-"));
}

test("helperSandbox pre-creates desktopRoot and denies all sensitive dataDir entries", () => {
  const root = scratch();
  const saved = process.env.FARADAY_NO_HELPER_SANDBOX;
  delete process.env.FARADAY_NO_HELPER_SANDBOX;
  try {
    const dataDir = join(root, "data");
    const spec = helperSandbox(join(root, "copy"), "faraday-no-such-helper", dataDir);
    assert.ok(spec);
    assert.equal(existsSync(join(dataDir, "desktop")), true, "desktopRoot should be pre-created");
    for (const name of DATA_DIR_DENY_NAMES) {
      assert.ok(spec.denyPaths?.includes(join(dataDir, name)), `missing deny path for ${name}`);
    }
  } finally {
    if (saved !== undefined) process.env.FARADAY_NO_HELPER_SANDBOX = saved;
    rmSync(root, { recursive: true, force: true });
  }
});

test("sandboxArgs and sandboxExecArgs mask sensitive dataDir paths when dataDir is provided", () => {
  const root = scratch();
  try {
    const ws = join(root, "ws");
    const dataDir = join(root, "data");
    const desktop = join(dataDir, "desktop");
    const secrets = join(dataDir, "secrets.json");
    const db = join(dataDir, "faraday.db");
    const ledger = join(dataDir, "ledger.db");
    const stop = join(dataDir, "STOP");
    const config = join(dataDir, "config");
    mkdirSync(ws, { recursive: true });
    mkdirSync(desktop, { recursive: true });
    mkdirSync(config, { recursive: true });
    writeFileSync(secrets, "{}");
    writeFileSync(db, "");
    writeFileSync(ledger, "");
    writeFileSync(stop, "");

    for (const argv of [
      sandboxArgs(ws, "true", false, dataDir),
      sandboxExecArgs(ws, "/bin/true", [], false, dataDir),
    ]) {
      assert.ok(argv.includes("--tmpfs") && argv.includes(desktop), "desktop tmpfs mask present");
      assert.ok(argv.includes(config), "config tmpfs mask present");
      for (const file of [secrets, db, ledger, stop]) {
        const idx = argv.indexOf(file);
        assert.ok(idx >= 2 && argv[idx - 2] === "--ro-bind" && argv[idx - 1] === "/dev/null", `file masked: ${file}`);
      }
      assert.ok(argv.indexOf(secrets) < argv.indexOf("--"), "mask comes before --");
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("sandboxArgs and sandboxExecArgs with no explicit dataDir mask sensitive entries from FARADAY_HOME", () => {
  const root = scratch();
  const savedHome = process.env.FARADAY_HOME;
  try {
    const ws = join(root, "ws");
    const dataDir = join(root, "faraday-home");
    const desktop = join(dataDir, "desktop");
    const backups = join(dataDir, "backups");
    const secrets = join(dataDir, "secrets.json");
    const token = join(dataDir, "control.token");
    const db = join(dataDir, "faraday.db");
    mkdirSync(ws, { recursive: true });
    mkdirSync(desktop, { recursive: true });
    mkdirSync(backups, { recursive: true });
    writeFileSync(secrets, "{}");
    writeFileSync(token, "tok");
    writeFileSync(db, "");
    process.env.FARADAY_HOME = dataDir;

    for (const argv of [
      sandboxArgs(ws, "true", false),
      sandboxExecArgs(ws, "/bin/true", [], false),
    ]) {
      assert.ok(argv.includes("--tmpfs") && argv.includes(desktop), "desktop tmpfs mask present");
      assert.ok(argv.includes(backups), "backups tmpfs mask present");
      for (const file of [secrets, token, db]) {
        const idx = argv.indexOf(file);
        assert.ok(idx >= 2 && argv[idx - 2] === "--ro-bind" && argv[idx - 1] === "/dev/null", `file masked: ${file}`);
      }
      assert.ok(argv.indexOf(secrets) < argv.indexOf("--"), "mask comes before --");
    }
  } finally {
    if (savedHome === undefined) delete process.env.FARADAY_HOME;
    else process.env.FARADAY_HOME = savedHome;
    rmSync(root, { recursive: true, force: true });
  }
});

test("nodeSpawner strips DBUS_SESSION_BUS_ADDRESS and XDG_RUNTIME_DIR from child env", async () => {
  const prevDbus = process.env.DBUS_SESSION_BUS_ADDRESS;
  const prevXdg = process.env.XDG_RUNTIME_DIR;
  process.env.DBUS_SESSION_BUS_ADDRESS = "unix:path=/tmp/fake-dbus";
  process.env.XDG_RUNTIME_DIR = "/tmp/fake-runtime";
  try {
    const spawner = createNodeAcpSpawner();
    const out = await new Promise<string>((resolve) => {
      let buf = "";
      const proc = spawner({
        command: process.execPath,
        args: ["-e", "console.log(JSON.stringify({dbus: process.env.DBUS_SESSION_BUS_ADDRESS, xdg: process.env.XDG_RUNTIME_DIR}))"],
        cwd: process.cwd(),
      });
      proc.onStdout((chunk) => { buf += chunk; });
      proc.onExit(() => resolve(buf.trim()));
    });
    const parsed = JSON.parse(out) as { dbus?: string; xdg?: string };
    assert.equal(parsed.dbus, undefined);
    assert.equal(parsed.xdg, undefined);
  } finally {
    if (prevDbus === undefined) delete process.env.DBUS_SESSION_BUS_ADDRESS;
    else process.env.DBUS_SESSION_BUS_ADDRESS = prevDbus;
    if (prevXdg === undefined) delete process.env.XDG_RUNTIME_DIR;
    else process.env.XDG_RUNTIME_DIR = prevXdg;
  }
});

test("safeHelperEnv in orchestrator.ts does not allowlist DBUS_SESSION_BUS_ADDRESS or XDG_RUNTIME_DIR", () => {
  const src = readFileSync(join(process.cwd(), "packages/kernel/src/orchestrator.ts"), "utf8");
  const start = src.indexOf("function safeHelperEnv(");
  assert.ok(start > 0);
  const body = src.slice(start, src.indexOf("\n}\n", start));
  assert.equal(body.includes("DBUS_SESSION_BUS_ADDRESS"), false);
  assert.equal(body.includes("XDG_RUNTIME_DIR"), false);
});

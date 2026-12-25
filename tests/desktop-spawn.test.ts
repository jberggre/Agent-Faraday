// The real desktop spawner's refusals, checked without starting anything: display :1 in any form,
// the owner's bus or runtime folder in any variable, and argv naming :1. The viewer is held back.
// Also: a daemon under node --test with no injected spawner refuses to start real processes.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { checkLaunch, launchWatchdog, realDesktopSpawn } from "../apps/daemon/src/desktopSpawn.ts";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { tempDir } from "./helpers.ts";

const ENV = { DISPLAY: ":99", XAUTHORITY: "/var/lib/faraday-test/desktop/Xauthority", HOME: "/var/lib/faraday-test/desktop/profile", PATH: "/usr/bin:/bin" };
const XVFB = ["Xvfb", ":99", "-auth", ENV.XAUTHORITY, "-nolisten", "tcp"];

test("a clean launch on :99 passes", () => {
  assert.equal(checkLaunch(XVFB, ENV), null);
});

test("display :1 is refused in DISPLAY, in any spelling", () => {
  for (const display of [":1", ":1.0", "localhost:1", "unix:1", "127.0.0.1:1.0"]) {
    assert.match(checkLaunch(XVFB, { ...ENV, DISPLAY: display }) ?? "", /real desktop/, display);
  }
});

test("display :1 is refused in argv", () => {
  assert.match(checkLaunch(["Xvfb", ":1", "-auth", ENV.XAUTHORITY], ENV) ?? "", /real desktop/);
  assert.match(checkLaunch(["x11vnc", "-display", ":1"], ENV) ?? "", /real desktop/);
});

test("the owner's bus or runtime folder in any variable is refused", () => {
  assert.match(checkLaunch(XVFB, { ...ENV, DBUS_SESSION_BUS_ADDRESS: "unix:path=/run/user/1000/bus" }) ?? "", /owner/);
  assert.match(checkLaunch(XVFB, { ...ENV, AT_SPI_BUS_ADDRESS: "unix:path=/run/user/1000/at-spi/bus" }) ?? "", /owner/);
  assert.match(checkLaunch(XVFB, { ...ENV, XDG_RUNTIME_DIR: "/run/user/1000" }) ?? "", /owner/);
});

test("a variable outside the clean list is refused (the environment is built from nothing)", () => {
  assert.match(checkLaunch(XVFB, { ...ENV, LD_PRELOAD: "/tmp/x.so" }) ?? "", /LD_PRELOAD/);
});

test("the real spawner refuses before starting anything", async () => {
  await assert.rejects(Promise.resolve().then(() => realDesktopSpawn(XVFB, { ...ENV, DISPLAY: ":1" })), /real desktop/);
});

test("the viewer is held back: x11vnc is never started and its child is inert", async () => {
  const child = await realDesktopSpawn(["x11vnc", "-display", ":99"], ENV);
  assert.equal(child.pid, -1);
  child.kill();
});

test("under node --test with no injected spawner, start refuses to run real processes", async (t) => {
  const previous = process.env.FARADAY_DESKTOP;
  process.env.FARADAY_DESKTOP = "1";
  const tmp = tempDir();
  const webDist = join(tmp.dir, "web");
  mkdirSync(webDist, { recursive: true });
  const running = await createFaradayServer({ dataDir: join(tmp.dir, "data"), port: 0, seedSample: false, startScheduler: false, token: "t", webDist });
  t.after(async () => {
    const closed = running.close();
    running.server.closeAllConnections?.();
    await closed;
    tmp.cleanup();
    if (previous === undefined) delete process.env.FARADAY_DESKTOP;
    else process.env.FARADAY_DESKTOP = previous;
  });
  const base = running.url.replace(/\/$/, "");
  const headers = { authorization: "Bearer t", "content-type": "application/json" };
  await fetch(`${base}/api/desktop/settings`, { method: "PUT", headers, body: JSON.stringify({ enabled: true }) });
  const res = await fetch(`${base}/api/desktop/start`, { method: "POST", headers, body: "{}" });
  const json = (await res.json()) as { ok: boolean; error: string };
  assert.equal(res.status, 500);
  assert.match(json.error, /tests/);
});

test("display :1 is refused by the watchdog launcher and by the watchdog itself", async () => {
  const opts = { pidsFile: "/nonexistent/pids.json", deadline: "2026-12-20T10:05:00.000Z", parentPid: process.pid, stopFile: "/nonexistent/stop", display: 1 };
  assert.throws(() => launchWatchdog(opts), /real desktop/);
  const script = fileURLToPath(new URL("../packages/kernel/src/desktop/watchdog.ts", import.meta.url));
  const child = spawn(process.execPath, ["--disable-warning=ExperimentalWarning", script, JSON.stringify(opts)], { env: { PATH: "/usr/bin:/bin" }, stdio: "ignore" });
  const code = await new Promise<number | null>((resolve) => child.once("exit", resolve));
  assert.equal(code, 2, "the watchdog exits at once with code 2 for display :1");
});

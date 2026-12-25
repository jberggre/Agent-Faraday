// Live proof for the desktop routes. Gated: skipped unless FARADAY_LIVE_DESKTOP=1. Run it under
// `env -i` so nothing from the owner's session is inherited. It starts the real session on :99
// (Xvfb with a 0600 cookie, a private dbus-daemon, the watchdog) through the daemon routes, checks
// status and the cookie, presses Stop, and proves nothing remains. It never touches display :1.
import test from "node:test";
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { promisify } from "node:util";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { displayInUse, launchWatchdog, realDesktopSpawn } from "../apps/daemon/src/desktopSpawn.ts";
import { alive } from "../packages/kernel/src/desktop/watchdog.ts";
import { tempDir } from "./helpers.ts";

const run = promisify(execFile);
const LIVE = process.env.FARADAY_LIVE_DESKTOP === "1";
const SOCKET = "/tmp/.X11-unix/X99";
const LOCK = "/tmp/.X99-lock";

async function waitFor(check: () => boolean, ms: number): Promise<boolean> {
  const until = Date.now() + ms;
  while (Date.now() < until) {
    if (check()) return true;
    await new Promise((r) => setTimeout(r, 100));
  }
  return check();
}

async function xdpyinfo(xauthority: string): Promise<boolean> {
  try {
    await run("/usr/bin/xdpyinfo", ["-display", ":99"], { env: { PATH: "/usr/bin:/bin", XAUTHORITY: xauthority }, timeout: 5000 });
    return true;
  } catch {
    return false;
  }
}

test("live: start the real session on :99 through the routes, stop it, nothing remains", { skip: LIVE ? false : "set FARADAY_LIVE_DESKTOP=1 to run the live desktop route proof" }, async (t) => {
  for (const key of ["DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY", "AT_SPI_BUS_ADDRESS"]) {
    assert.equal(process.env[key], undefined, `${key} is inherited; run this test under env -i`);
  }
  assert.equal(displayInUse(99), false, "display :99 is already in use; refusing to share it");
  t.diagnostic(`before: ${SOCKET} exists ${existsSync(SOCKET)}, ${LOCK} exists ${existsSync(LOCK)} (a lock naming a dead pid is stale)`);
  const previous = process.env.FARADAY_DESKTOP;
  process.env.FARADAY_DESKTOP = "1";
  const tmp = tempDir();
  const webDist = join(tmp.dir, "web");
  mkdirSync(webDist, { recursive: true });
  const dataDir = join(tmp.dir, "data");
  const running = await createFaradayServer({
    dataDir, port: 0, seedSample: false, startScheduler: false, token: "live", webDist,
    desktop: { spawn: realDesktopSpawn, launchWatchdog },
  });
  let pids: number[] = [];
  let watchdog = -1;
  t.after(async () => {
    const closed = running.close();
    running.server.closeAllConnections?.();
    await closed;
    for (const pid of [...pids, watchdog]) {
      if (pid > 1) try { process.kill(-pid, "SIGKILL"); } catch { /* gone */ }
    }
    tmp.cleanup();
    if (previous === undefined) delete process.env.FARADAY_DESKTOP;
    else process.env.FARADAY_DESKTOP = previous;
  });
  const base = running.url.replace(/\/$/, "");
  const headers = { authorization: "Bearer live", "content-type": "application/json" };
  const call = async (method: string, path: string, body?: unknown) => {
    const res = await fetch(`${base}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    return { status: res.status, json: (await res.json()) as Record<string, any> };
  };

  assert.equal((await call("POST", "/api/desktop/start", {})).status, 403, "refused before the opt-in");
  await call("PUT", "/api/desktop/settings", { enabled: true });
  const started = await call("POST", "/api/desktop/start", { minutes: 1 });
  assert.equal(started.status, 200, JSON.stringify(started.json));
  const desktopDir = join(dataDir, "desktop");
  const authFile = join(desktopDir, "Xauthority");
  const record = JSON.parse(readFileSync(join(desktopDir, "watchdog.json"), "utf8")) as { pid: number; pidsFile: string };
  pids = JSON.parse(readFileSync(record.pidsFile, "utf8")) as number[];
  watchdog = record.pid;
  t.diagnostic(`started: display ${started.json.display}, grant ${started.json.grant.startedAt} -> ${started.json.grant.expiresAt}, viewer ${started.json.viewer}`);
  t.diagnostic(`child pids ${JSON.stringify(pids)} (Xvfb, dbus-daemon; viewer held back), watchdog pid ${watchdog}`);

  const status = await call("GET", "/api/desktop/status");
  assert.equal(status.json.running, true);
  assert.equal(status.json.display, ":99");
  assert.equal(status.json.viewer, "view-only");
  assert.equal(pids.length, 2);
  assert.ok([...pids, watchdog].every(alive), "Xvfb, the bus and the watchdog are running");
  assert.equal(statSync(authFile).mode & 0o777, 0o600);
  assert.ok(existsSync(SOCKET));
  assert.equal(await xdpyinfo(authFile), true, "xdpyinfo works with the cookie");
  assert.equal(await xdpyinfo(join(tmp.dir, "no-cookie")), false, "xdpyinfo is refused without the cookie");
  t.diagnostic("status running on :99; xdpyinfo with cookie ok, without cookie refused; cookie mode 0600");

  const stopped = await call("POST", "/api/desktop/stop");
  assert.equal(stopped.json.running, false);
  assert.equal(stopped.json.grant.state, "stopped");
  assert.ok(await waitFor(() => ![...pids, watchdog].some(alive), 6000), "every process is gone");
  assert.ok(await waitFor(() => !existsSync(SOCKET) && !existsSync(LOCK), 3000), "the X socket and lock are gone");
  assert.equal(existsSync(authFile), false, "the cookie is removed");
  t.diagnostic(`after stop: pids alive ${JSON.stringify([...pids, watchdog].filter(alive))}, ${SOCKET} exists ${existsSync(SOCKET)}, ${LOCK} exists ${existsSync(LOCK)}, cookie exists ${existsSync(authFile)}`);
});

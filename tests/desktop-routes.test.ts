// Desktop routes over HTTP against a temp-data-folder daemon with a fake spawner and a fake watchdog.
// Off unless FARADAY_DESKTOP=1; start refused unless the owner opt-in is on; grant 5 minutes, max 30;
// view-only by default; takeover is a toggle that is audited and reverts when the grant ends; stop
// works while a start is hung; display :1 is refused. Nothing here starts a real process.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, statSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { createFaradayServer, type FaradayServer } from "../apps/daemon/src/server.ts";
import type { SpawnedProcess, Spawner } from "../packages/kernel/src/desktop/session.ts";
import type { WatchdogLauncher, WatchdogOptions } from "../packages/kernel/src/desktop/desktopControl.ts";
import { tempDir } from "./helpers.ts";

const TOKEN = "desktop-route-token";
const T0 = "2026-12-20T10:00:00.000Z";
type Json = Record<string, any>;
type Child = { argv: string[]; env: Record<string, string>; killed: number; exitCb?: () => void };

function fakes(hangOn?: string) {
  const children: Child[] = [];
  const watchdogs: Array<WatchdogOptions & { stopped: number }> = [];
  const spawn: Spawner = (argv, env) => {
    const child: Child = { argv, env, killed: 0 };
    children.push(child);
    const proc: SpawnedProcess = {
      pid: 4000 + children.length,
      busAddress: argv[0] === "dbus-daemon" ? "unix:path=/run/faraday-test/bus" : undefined,
      kill() {
        child.killed += 1;
        child.exitCb?.();
      },
      onExit(cb) {
        child.exitCb = cb;
      },
    };
    if (argv[0] === hangOn) return new Promise<SpawnedProcess>(() => {});
    return proc;
  };
  const launchWatchdog: WatchdogLauncher = (opts) => {
    const entry = { ...opts, stopped: 0 };
    watchdogs.push(entry);
    return { pid: 9001, stop: () => { entry.stopped += 1; } };
  };
  return { spawn, launchWatchdog, children, watchdogs };
}

async function startDaemon(t: test.TestContext, opts: { flag?: boolean; display?: number; hangOn?: string } = {}) {
  const previous = process.env.FARADAY_DESKTOP;
  if (opts.flag === false) delete process.env.FARADAY_DESKTOP;
  else process.env.FARADAY_DESKTOP = "1";
  const tmp = tempDir();
  const webDist = join(tmp.dir, "web");
  mkdirSync(webDist, { recursive: true });
  const f = fakes(opts.hangOn);
  const clock = { now: T0 };
  const running: FaradayServer = await createFaradayServer({
    dataDir: join(tmp.dir, "data"),
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: TOKEN,
    webDist,
    desktop: { spawn: f.spawn, launchWatchdog: f.launchWatchdog, now: () => clock.now, display: opts.display },
  });
  t.after(async () => {
    const closed = running.close();
    running.server.closeAllConnections?.();
    await closed;
    tmp.cleanup();
    if (previous === undefined) delete process.env.FARADAY_DESKTOP;
    else process.env.FARADAY_DESKTOP = previous;
  });
  const base = running.url.replace(/\/$/, "");
  const call = async (method: string, path: string, body?: unknown, token: string | null = TOKEN) => {
    const headers: Record<string, string> = { "content-type": "application/json" };
    if (token !== null) headers.authorization = `Bearer ${token}`;
    const res = await fetch(`${base}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    return { status: res.status, json: JSON.parse(await res.text()) as Json };
  };
  const optIn = () => call("PUT", "/api/desktop/settings", { enabled: true });
  return { running, call, optIn, clock, dataDir: join(tmp.dir, "data"), ...f };
}

test("every desktop route needs the local token", async (t) => {
  const d = await startDaemon(t);
  for (const [method, path] of [["GET", "/api/desktop/status"], ["POST", "/api/desktop/start"], ["POST", "/api/desktop/stop"], ["POST", "/api/desktop/takeover"], ["PUT", "/api/desktop/settings"]]) {
    const out = await d.call(method, path, method === "GET" ? undefined : {}, null);
    assert.equal(out.status, 401, `${method} ${path} must be refused without the token`);
  }
  assert.equal(d.children.length, 0);
});

test("without FARADAY_DESKTOP=1 nothing exists: status says unavailable and start is off", async (t) => {
  const d = await startDaemon(t, { flag: false });
  const status = await d.call("GET", "/api/desktop/status");
  assert.equal(status.status, 200);
  assert.equal(status.json.available, false);
  assert.equal(status.json.running, false);
  assert.equal((await d.call("PUT", "/api/desktop/settings", { enabled: true })).status, 404);
  const start = await d.call("POST", "/api/desktop/start", {});
  assert.equal(start.status, 404);
  assert.match(start.json.error, /desktop control is off/);
  assert.equal(d.children.length, 0);
});

test("the opt-in is off by default, carries the Experimental warning, and start is refused", async (t) => {
  const d = await startDaemon(t);
  const status = await d.call("GET", "/api/desktop/status");
  assert.equal(status.json.available, true);
  assert.equal(status.json.enabled, false);
  assert.match(status.json.experimentalWarning, /^Experimental/);
  assert.equal(status.json.viewer, "view-only");
  assert.equal(status.json.grant, null);
  const start = await d.call("POST", "/api/desktop/start", {});
  assert.equal(start.status, 403);
  assert.match(start.json.error, /switched off/);
  assert.equal(d.children.length, 0);
  assert.equal(d.watchdogs.length, 0);
});

test("the opt-in is stored in config/desktop.json with mode 0600 and checked", async (t) => {
  const d = await startDaemon(t);
  assert.equal((await d.call("PUT", "/api/desktop/settings", { enabled: "yes" })).status, 400);
  const out = await d.optIn();
  assert.equal(out.status, 200);
  assert.equal(out.json.enabled, true);
  const file = join(d.dataDir, "config", "desktop.json");
  assert.equal(statSync(file).mode & 0o777, 0o600);
  assert.deepEqual(JSON.parse(readFileSync(file, "utf8")), { desktopControl: { enabled: true } });
  assert.ok(d.running.service.store.listAudit(50).some((a) => a.kind === "desktop.optin"));
});

test("start brings up the session with a 5 minute grant, view-only, and a watchdog on the grant end", async (t) => {
  const d = await startDaemon(t);
  await d.optIn();
  const out = await d.call("POST", "/api/desktop/start", {});
  assert.equal(out.status, 200, JSON.stringify(out.json));
  assert.equal(out.json.running, true);
  assert.equal(out.json.viewer, "view-only");
  assert.equal(out.json.display, ":99");
  assert.equal(out.json.grant.state, "active");
  assert.equal(Date.parse(out.json.grant.expiresAt) - Date.parse(out.json.grant.startedAt), 5 * 60_000);
  assert.deepEqual(d.children.map((c) => c.argv[0]), ["Xvfb", "dbus-daemon", "x11vnc"]);
  assert.equal(d.watchdogs.length, 1);
  assert.equal(d.watchdogs[0].deadline, out.json.grant.expiresAt);
  assert.equal(d.watchdogs[0].parentPid, process.pid);
  assert.equal(d.watchdogs[0].display, 99);
  assert.deepEqual(JSON.parse(readFileSync(d.watchdogs[0].pidsFile, "utf8")), [4001, 4002, 4003]);
  assert.equal((await d.call("POST", "/api/desktop/start", {})).status, 409, "a second start is refused while running");
  assert.ok(d.running.service.store.listAudit(50).some((a) => a.kind === "desktop.start"));
});

test("a grant asked for 99 minutes is clamped to 30", async (t) => {
  const d = await startDaemon(t);
  await d.optIn();
  const out = await d.call("POST", "/api/desktop/start", { minutes: 99 });
  assert.equal(Date.parse(out.json.grant.expiresAt) - Date.parse(out.json.grant.startedAt), 30 * 60_000);
});

test("takeover is a toggle, audited, refused when not running, and reverts when the grant ends", async (t) => {
  const d = await startDaemon(t);
  await d.optIn();
  assert.equal((await d.call("POST", "/api/desktop/takeover")).status, 409);
  await d.call("POST", "/api/desktop/start", {});
  assert.equal((await d.call("POST", "/api/desktop/takeover")).json.viewer, "takeover");
  assert.equal((await d.call("POST", "/api/desktop/takeover")).json.viewer, "view-only");
  assert.equal((await d.call("POST", "/api/desktop/takeover")).json.viewer, "takeover");
  const kinds = d.running.service.store.listAudit(50).filter((a) => a.kind === "desktop.takeover");
  assert.equal(kinds.length, 3);

  d.clock.now = "2026-12-20T10:05:00.000Z";
  const after = await d.call("GET", "/api/desktop/status");
  assert.equal(after.json.running, false);
  assert.equal(after.json.viewer, "view-only");
  assert.equal(after.json.grant.state, "expired");
  assert.ok(d.children.every((c) => c.killed >= 1), "every child is killed when the grant ends");
  assert.equal(d.watchdogs[0].stopped, 1);
});

test("stop kills every child and the watchdog, and is safe to press twice", async (t) => {
  const d = await startDaemon(t);
  await d.optIn();
  await d.call("POST", "/api/desktop/start", {});
  const out = await d.call("POST", "/api/desktop/stop");
  assert.equal(out.status, 200);
  assert.equal(out.json.running, false);
  assert.equal(out.json.grant.state, "stopped");
  assert.ok(d.children.every((c) => c.killed >= 1));
  assert.equal(d.watchdogs[0].stopped, 1);
  assert.equal((await d.call("POST", "/api/desktop/stop")).status, 200);
  const again = await d.call("POST", "/api/desktop/start", {});
  assert.equal(again.status, 200, "a new start after Stop works");
  assert.notEqual(d.watchdogs[1].pidsFile, d.watchdogs[0].pidsFile, "each start has its own pids file");
  assert.notEqual(d.watchdogs[1].stopFile, d.watchdogs[0].stopFile, "each start has its own stop file");
  assert.ok(d.running.service.store.listAudit(50).some((a) => a.kind === "desktop.stop"));
});

test("stop works while a start is hung on a child that never comes up", async (t) => {
  const d = await startDaemon(t, { hangOn: "x11vnc" });
  await d.optIn();
  void d.call("POST", "/api/desktop/start", {}).catch(() => undefined);
  for (let i = 0; i < 50 && d.children.length < 3; i++) await new Promise((r) => setTimeout(r, 10));
  assert.equal(d.children.length, 3);
  const out = await d.call("POST", "/api/desktop/stop");
  assert.equal(out.status, 200);
  assert.equal(out.json.running, false);
  assert.equal(d.children[0].killed, 1, "Xvfb was killed");
  assert.equal(d.children[1].killed, 1, "the private bus was killed");
  assert.equal(d.watchdogs[0].stopped, 1);
});

test("display :1 is refused at the route layer and nothing starts", async (t) => {
  const d = await startDaemon(t, { display: 1 });
  await d.optIn();
  const out = await d.call("POST", "/api/desktop/start", {});
  assert.equal(out.status, 400);
  assert.match(out.json.error, /real desktop/);
  assert.equal(d.children.length, 0);
  assert.equal(d.watchdogs.length, 0);
});

test("switching the opt-in off while running stops the session", async (t) => {
  const d = await startDaemon(t);
  await d.optIn();
  await d.call("POST", "/api/desktop/start", {});
  const out = await d.call("PUT", "/api/desktop/settings", { enabled: false });
  assert.equal(out.json.enabled, false);
  assert.equal(out.json.running, false);
  assert.ok(d.children.every((c) => c.killed >= 1));
});

test("a blocked target window is refused; Freebuff gets the strike warning at the grant", async (t) => {
  const d = await startDaemon(t);
  await d.optIn();
  const blocked = await d.call("POST", "/api/desktop/start", { target: { wmClass: "gnome-terminal", title: "bash", exe: "/usr/bin/gnome-terminal", pidTree: [] } });
  assert.equal(blocked.status, 403);
  assert.match(blocked.json.error, /terminal/);
  assert.equal(d.children.length, 0);
  const status = await d.call("GET", "/api/desktop/status");
  assert.match(status.json.grantWarning, /Freebuff or DeepAI Code/);
  const out = await d.call("POST", "/api/desktop/start", { target: { wmClass: "freebuff", title: "Freebuff", exe: "/opt/freebuff", pidTree: [] } });
  assert.equal(out.status, 200);
  assert.match(out.json.warning, /strikes/);
});

test("a child that exits on its own ends the grant and reverts the viewer", async (t) => {
  const d = await startDaemon(t);
  await d.optIn();
  await d.call("POST", "/api/desktop/start", {});
  await d.call("POST", "/api/desktop/takeover");
  d.children[0].exitCb?.();
  await new Promise((r) => setTimeout(r, 20));
  const status = await d.call("GET", "/api/desktop/status");
  assert.equal(status.json.running, false);
  assert.equal(status.json.viewer, "view-only");
  assert.equal(status.json.grant.state, "stopped");
  assert.equal(d.watchdogs[0].stopped, 1);
});

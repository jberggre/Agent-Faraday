// The page carries no key. A browser is let in once, with a one-time code that only someone who can read Faraday's
// data folder can ask for, and keeps the key for itself. This holds whether or not Faraday can tell who is calling.

import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { fileURLToPath } from "node:url";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { entryCodes } from "../apps/daemon/src/entryCodes.ts";
import { letIn, enterWith, currentKey, type Browser } from "../apps/web/src/letIn.ts";
import { tempDir } from "./helpers.ts";

async function setup(t: { after(fn: () => unknown): void }) {
  const tmp = tempDir();
  const web = join(tmp.dir, "web");
  mkdirSync(web);
  writeFileSync(join(web, "index.html"), "<html><head></head><body></body></html>");
  const app = await createFaradayServer({ dataDir: join(tmp.dir, "data"), port: 0, seedSample: false, startScheduler: false, token: "the-key", webDist: web });
  t.after(async () => {
    const closed = app.close();
    app.server.closeAllConnections?.();
    await closed;
    tmp.cleanup();
  });
  const post = async (path: string, body: unknown, key?: string) => {
    const res = await fetch(`${app.url}api/${path}`, {
      method: "POST",
      headers: { "content-type": "application/json", ...(key ? { authorization: `Bearer ${key}` } : {}) },
      body: JSON.stringify(body),
    });
    return { status: res.status, body: (await res.json()) as { key?: string; code?: string; link?: string; token?: string; device?: { id: string } } };
  };
  return { app, post, data: join(tmp.dir, "data") };
}

test("no page carries the key", async (t) => {
  const { app } = await setup(t);
  for (const path of ["", "index.html", "some/page"]) {
    const res = await fetch(`${app.url}${path}`);
    assert.equal(res.status, 200, path);
    const html = await res.text();
    assert.doesNotMatch(html, /the-key|__FARADAY_TOKEN__/, path);
    assert.match(html, /__FARADAY_PORT__/, path);
  }
});

test("a one-time code gives the key once", async (t) => {
  const { app, post } = await setup(t);
  const link = app.entryLink();
  assert.ok(link.startsWith(`${app.url}#enter=`), link);
  assert.doesNotMatch(link, /the-key/);
  const code = link.split("#enter=")[1];
  assert.equal((await post("enter", { code: "0".repeat(code.length) })).status, 401);
  assert.equal((await post("enter", {})).status, 401);
  const first = await post("enter", { code });
  assert.equal(first.status, 200);
  assert.equal(first.body.key, "the-key");
  const second = await post("enter", { code });
  assert.equal(second.status, 401);
  assert.equal(second.body.key, undefined);
});

test("only the control key can ask for a code, a paired device cannot", async (t) => {
  const { app, post } = await setup(t);
  assert.equal((await post("enter/code", {})).status, 401);
  const paired = await post("devices/pair", { name: "phone", kind: "phone" }, "the-key");
  assert.ok(paired.body.token);
  assert.equal((await post("enter/code", {}, paired.body.token)).status, 403);
  const issued = await post("enter/code", {}, "the-key");
  assert.equal(issued.status, 200);
  assert.ok(issued.body.link?.includes(`#enter=${issued.body.code}`));
  assert.equal((await post("enter", { code: issued.body.code })).body.key, "the-key");
  // The device's own key still works as before.
  assert.equal((await fetch(`${app.url}api/health`, { headers: { authorization: `Bearer ${paired.body.token}` } })).status, 200);
});

test("a paired device cannot pair or revoke, and a revoked one stops hearing events", async (t) => {
  const { app, post } = await setup(t);
  const paired = await post("devices/pair", { name: "phone", kind: "phone" }, "the-key");
  const key = paired.body.token as string;
  assert.equal((await post("devices/pair", { name: "spare" }, key)).status, 403);
  assert.equal((await post(`devices/${paired.body.device?.id}/revoke`, {}, key)).status, 403);
  const stream = await fetch(`${app.url}api/events`, { headers: { authorization: `Bearer ${key}` } });
  app.service.registry.revokeDevice(paired.body.device?.id ?? "");
  await stream.text(); // ends only if the daemon closed it, at the next heartbeat at the latest
});

test("a code runs out, and old ones are dropped", () => {
  let now = 1_000;
  const codes = entryCodes(() => now);
  const late = codes.issue();
  now += 10 * 60_000 + 1;
  assert.equal(codes.redeem(late), false);
  const many = Array.from({ length: 30 }, () => codes.issue());
  assert.equal(codes.redeem(many[0]), false);
  assert.equal(codes.redeem(many[29]), true);
  assert.equal(new Set(many).size, 30);
  assert.match(many[0], /^[0-9a-f]{32}$/);
});

function browser(t: { after(fn: () => unknown): void }, app: { url: string }, at: string, stored = new Map<string, string>()) {
  const location = new URL(at);
  const seen: string[] = [];
  const env: Browser = {
    location,
    storage: { getItem: (k) => stored.get(k) ?? null, setItem: (k, v) => void stored.set(k, v), removeItem: (k) => void stored.delete(k) },
    fetch: (path, init) => fetch(new URL(path, app.url), init),
    forgetHash: () => void (location.hash = ""),
    goTo: (url) => void seen.push(url),
  };
  return { env, stored, location, seen };
}

test("the web page: locked at first, let in by the link, still in from the bookmark", async (t) => {
  const { app } = await setup(t);
  const stored = new Map<string, string>();
  const first = browser(t, app, app.url, stored);
  assert.equal(await letIn(first.env), "locked");
  const linked = browser(t, app, app.entryLink(), stored);
  assert.equal(await letIn(linked.env), "in");
  assert.equal(currentKey(), "the-key");
  assert.equal(linked.location.hash, "");
  assert.equal(await letIn(browser(t, app, app.url, stored).env), "in");
});

test("the web page: a used or wrong link does not undo a browser that is already in", async (t) => {
  const { app } = await setup(t);
  const stored = new Map<string, string>([["faraday.key", "the-key"]]);
  assert.equal(await letIn(browser(t, app, `${app.url}#enter=nonsense`, stored).env), "in");
});

test("the web page: a key that no longer works is forgotten", async (t) => {
  const { app } = await setup(t);
  const stored = new Map<string, string>([["faraday.key", "an-old-key"]]);
  assert.equal(await letIn(browser(t, app, app.url, stored).env), "locked");
  assert.equal(stored.size, 0);
});

test("the web page: a typed code, link or paired device's key lets the browser in", async (t) => {
  const { app, post } = await setup(t);
  for (const typed of [app.entryLink(), app.entryLink().split("#enter=")[1]]) {
    const b = browser(t, app, app.url);
    assert.equal(await enterWith(`  ${typed}\n`, b.env), true);
    assert.equal(b.stored.get("faraday.key"), "the-key");
  }
  const paired = await post("devices/pair", { name: "phone", kind: "phone" }, "the-key");
  const b = browser(t, app, app.url);
  assert.equal(await enterWith(paired.body.token as string, b.env), true);
  assert.equal(b.stored.get("faraday.key"), paired.body.token);
  assert.equal(await enterWith("wrong", browser(t, app, app.url).env), false);
});

test("the web page: never keeps the key under a name another program could answer to", async (t) => {
  const { app } = await setup(t);
  const port = new URL(app.url).port;
  for (const host of ["localhost", "[::1]"]) {
    const b = browser(t, app, `http://${host}:${port}/#enter=abc`);
    assert.equal(await letIn(b.env), "moved");
    assert.deepEqual(b.seen, [`http://127.0.0.1:${port}/#enter=abc`]);
    assert.equal(b.stored.size, 0);
  }
});

const run = promisify(execFile);
const launcher = fileURLToPath(new URL("../bin/faraday.mjs", import.meta.url));

test("faraday open prints a link that works, and needs the data folder to do it", async (t) => {
  const { app, post, data } = await setup(t);
  process.title = "node faraday-test"; // the launcher checks that the process it finds is Faraday
  const { stdout } = await run(process.execPath, [launcher, "open", "--no-open"], { env: { ...process.env, FARADAY_HOME: data } });
  const code = /#enter=([0-9a-f]+)/.exec(stdout)?.[1];
  assert.ok(code, stdout);
  assert.ok(stdout.includes(`${app.url}#enter=`), stdout);
  assert.doesNotMatch(stdout, /the-key/);
  assert.equal((await post("enter", { code })).body.key, "the-key");
  await assert.rejects(run(process.execPath, [launcher, "open", "--no-open"], { env: { ...process.env, FARADAY_HOME: join(data, "empty") } }), /not running/);
});

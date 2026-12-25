// Nothing Faraday starts may get the key that controls it. The page does not carry it (tests/let-in.test.ts), and as a
// second lock a command or plugin that shares the network is refused even with a one-time code that leaked to it.

import test from "node:test";
import net from "node:net";
import assert from "node:assert/strict";
import { copyFileSync, mkdirSync, writeFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import { connect } from "node:net";
import { join } from "node:path";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { probeSandbox, runCommand, runExec } from "../apps/sys/src/index.ts";
import { publicTarget, startEgress } from "../apps/sys/src/egress.ts";
import { helperRefusal } from "../packages/kernel/src/orchestrator.ts";
import { isProtectedRead } from "../packages/kernel/src/policy.ts";
import { tempDir } from "./helpers.ts";

const proven = (await probeSandbox()).proven;

async function setup(t: { after(fn: () => unknown): void }) {
  const tmp = tempDir();
  const work = join(tmp.dir, "work");
  const web = join(tmp.dir, "web");
  mkdirSync(work);
  mkdirSync(web);
  writeFileSync(join(web, "index.html"), "<html><head></head><body></body></html>");
  copyFileSync(new URL("./helpers/keyAttack.py", import.meta.url), join(work, "attack.py"));
  const app = await createFaradayServer({ dataDir: join(tmp.dir, "data"), port: 0, seedSample: false, startScheduler: false, token: "the-key", webDist: web });
  t.after(async () => {
    const closed = app.close();
    app.server.closeAllConnections?.();
    await closed;
    tmp.cleanup();
  });
  return { app, work, dataDir: join(tmp.dir, "data") };
}

test("a helper's sandbox has no way to Faraday at all", async (t) => {
  if (!proven) return t.skip("bubblewrap is not proven here");
  const { app, work, dataDir } = await setup(t);
  const result = await runExec({ file: "/usr/bin/python3", args: ["attack.py", String(app.port)], cwd: work, env: { PATH: "/usr/bin:/bin" }, sandbox: { workspaceDir: work, closed: { dataDir } } });
  assert.equal(result.sandboxed, true, result.stderr);
  assert.match(result.stdout, /plain -> failed/);
  assert.doesNotMatch(result.stdout, /HTTP\/1\.1 200|KEY LEAKED/, result.stdout);
  // Through the way out it does have, this computer is refused too.
  const through = await runExec({ file: "/bin/sh", args: ["-c", `curl -s -m 5 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${app.port}/" --proxy "$HTTP_PROXY"; echo; curl -s -m 5 -o /dev/null -w '%{http_connect}' -p --proxy "$HTTPS_PROXY" "https://localhost/"`], cwd: work, env: { PATH: "/usr/bin:/bin" }, sandbox: { workspaceDir: work, closed: { dataDir } } });
  assert.match(through.stdout, /403\s+403/, through.stdout + through.stderr);
});

const enter = async (app: { url: string }, code: string) =>
  (await fetch(`${app.url}api/enter`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ code }) })).status;

test("a command that shares the network is given no key, even with a code, by any of the tricks", async (t) => {
  if (!proven) return t.skip("bubblewrap is not proven here");
  const { app, work } = await setup(t);
  // The owner's browser is connected, as it usually is: one of the tricks borrows its port number.
  const owner = net.connect(app.port, "127.0.0.1");
  t.after(() => void owner.destroy());
  await new Promise((done) => owner.once("connect", done));
  const code = app.entryLink().split("#enter=")[1];
  const result = await runCommand({ workspaceRoot: work, command: `python3 attack.py ${app.port} ${code}`, network: "shared", sandboxed: true, timeoutMs: 30_000 });
  assert.equal(result.sandboxed, true, result.stderr);
  for (const attempt of ["plain", "thread with its own file table", "process that hides its files", "socket parked in flight", "same port as the owner, from another address"]) {
    assert.match(result.stdout, new RegExp(`${attempt} -> HTTP/1\\.1 403`), result.stdout);
  }
  assert.match(result.stdout, /the page -> HTTP\/1\.1 200 OK no key in it/);
  assert.doesNotMatch(result.stdout, /KEY LEAKED/);
  // The owner, on this computer, is let in as before once nothing is running.
  assert.equal(await enter(app, code), 200);
});

test("the owner is still let in while something Faraday started is running", async (t) => {
  if (!proven) return t.skip("bubblewrap is not proven here");
  const { app, work } = await setup(t);
  const running = runCommand({ workspaceRoot: work, command: "sleep 3", network: false, sandboxed: true, timeoutMs: 10_000 });
  await new Promise((done) => setTimeout(done, 500));
  assert.equal(await enter(app, app.entryLink().split("#enter=")[1]), 200);
  await running;
});

test("the page checker is given nothing of Faraday's", async (t) => {
  const { app } = await setup(t);
  const res = await fetch(app.url, { headers: { "user-agent": "FaradayBrowserCheck" } });
  assert.equal(res.status, 403);
});

test("the way out leads to public HTTPS addresses and nowhere else", async (t) => {
  const resolveHost = async (host: string) => ({ "public.example": ["93.184.216.34"], "sneaky.example": ["127.0.0.1"], "mixed.example": ["93.184.216.34", "10.0.0.2"], "mine.example": ["93.184.216.34"] })[host] ?? [];
  const env = { FARADAY_ALLOWED_HOSTS: "mine.example" } as NodeJS.ProcessEnv;
  assert.equal(await publicTarget("public.example", { resolveHost, env }), "93.184.216.34");
  for (const host of ["sneaky.example", "mixed.example", "mine.example", "127.0.0.1", "[::1]", "10.0.2.5", "localhost.", "nowhere.example"]) {
    assert.equal(await publicTarget(host, { resolveHost, env }), null, host);
  }

  // A name that checks as public but connects somewhere private is cut off.
  const local: Server = createServer();
  await new Promise<void>((done) => local.listen(0, "127.0.0.1", done));
  const port = (local.address() as { port: number }).port;
  const dialled: string[] = [];
  const egress = await startEgress({ resolveHost, env, dial: (_port, address) => (dialled.push(address), connect(port, "127.0.0.1")) });
  t.after(() => {
    egress.close();
    local.close();
  });
  const ask = (target: string) =>
    new Promise<string>((done) => {
      const socket = connect(egress.socketPath, () => socket.write(`CONNECT ${target} HTTP/1.1\r\nHost: ${target}\r\n\r\n`));
      socket.once("data", (data) => {
        done(String(data).split("\r\n")[0]);
        socket.destroy();
      });
    });
  assert.match(await ask("public.example:443"), / 403/);
  assert.deepEqual(dialled, ["93.184.216.34"], "the address that was checked is the one dialled");
  assert.match(await ask("public.example:22"), / 403/);
  assert.match(await ask("sneaky.example:443"), / 403/);
});

test("a helper Faraday can't shut in is not run, and says so", async () => {
  const saved = process.env.FARADAY_NO_HELPER_SANDBOX;
  delete process.env.FARADAY_NO_HELPER_SANDBOX;
  try {
    for (const id of ["copilot", "opencode", "hermes", "qwen", "codex", "gemini", "freebuff"]) assert.match((await helperRefusal(id, id)) ?? "", /can't shut .* in yet/, id);
    if (proven) assert.equal(await helperRefusal("claude", "Claude Code"), null);
  } finally {
    if (saved !== undefined) process.env.FARADAY_NO_HELPER_SANDBOX = saved;
  }
});

// The key now lives in the owner's browser. A project that holds the browser's own folders does not show them.
test("the browser's stores are hidden from commands and file reads, even in a project that holds them", async (t) => {
  const tmp = tempDir();
  const saved = process.env.HOME;
  process.env.HOME = tmp.dir;
  t.after(() => {
    process.env.HOME = saved;
    tmp.cleanup();
  });
  const stores = [".mozilla/firefox/p", ".config/google-chrome/Default/Local Storage/leveldb", ".config/chromium/Default", ".config/BraveSoftware/x", "snap/firefox/common", ".var/app/org.mozilla.firefox"];
  for (const store of stores) {
    mkdirSync(join(tmp.dir, store), { recursive: true });
    writeFileSync(join(tmp.dir, store, "kept"), "browser-kept-key");
    assert.ok(isProtectedRead(`${store}/kept`), store);
  }
  assert.ok(!isProtectedRead("src/chromium/build.ts"));
  if (!proven) return;
  const command = stores.map((store) => `cat '${store}/kept'`).join("; ");
  const result = await runCommand({ workspaceRoot: tmp.dir, command, network: false, sandboxed: true, timeoutMs: 20_000 });
  assert.equal(result.sandboxed, true, result.stderr);
  assert.doesNotMatch(result.stdout, /browser-kept-key/);
});

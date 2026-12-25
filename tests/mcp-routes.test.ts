// Daemon MCP routes over HTTP: token auth, add with a 400 reason, approval that returns the exact
// command line, start refused before approval, start and stop, stop-all, delete. The spawn is a fake.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { createFaradayServer, type FaradayServer } from "../apps/daemon/src/server.ts";
import { FakeMcpProcess } from "./helpers/fakeMcpProcess.ts";
import { tempDir } from "./helpers.ts";

const TOKEN = "mcp-route-token";
const ENV_NAME = "FARADAY_ROUTE_TEST_TOKEN";
const ENV_VALUE = "route-secret-value";

test("MCP routes: auth, add, approval with the command line, start, stop, stop-all and delete", async (t) => {
  const previousForce = process.env.FARADAY_FORCE_DEMO;
  const previousEnv = process.env[ENV_NAME];
  process.env.FARADAY_FORCE_DEMO = "1";
  process.env[ENV_NAME] = ENV_VALUE;
  const tmp = tempDir();
  const webDist = join(tmp.dir, "web");
  mkdirSync(webDist, { recursive: true });
  const procs: FakeMcpProcess[] = [];
  const running: FaradayServer = await createFaradayServer({
    dataDir: join(tmp.dir, "data"),
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: TOKEN,
    webDist,
    mcpSpawn: () => {
      const proc = new FakeMcpProcess();
      procs.push(proc);
      return proc;
    },
  });
  t.after(async () => {
    const closed = running.close();
    running.server.closeAllConnections?.();
    await closed;
    tmp.cleanup();
    if (previousForce === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previousForce;
    if (previousEnv === undefined) delete process.env[ENV_NAME];
    else process.env[ENV_NAME] = previousEnv;
  });

  const base = running.url.replace(/\/$/, "");
  const headers = { authorization: `Bearer ${TOKEN}`, "content-type": "application/json" };
  const call = async (method: string, path: string, body?: unknown) => {
    const res = await fetch(`${base}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    const text = await res.text();
    return { status: res.status, json: JSON.parse(text) as Record<string, any>, text };
  };

  assert.equal((await fetch(`${base}/api/mcp/servers`)).status, 401, "no token, no access");

  const empty = await call("GET", "/api/mcp/servers");
  assert.equal(empty.status, 200);
  assert.deepEqual(empty.json.servers, []);
  assert.equal(empty.json.max, 12);

  const noCommand = await call("POST", "/api/mcp/servers", { label: "Echo", args: [], envNames: [] });
  assert.equal(noCommand.status, 400);
  assert.equal(noCommand.json.ok, false);

  const badEnv = await call("POST", "/api/mcp/servers", { label: "Echo", command: process.execPath, args: [], envNames: ["BAD-NAME"] });
  assert.equal(badEnv.status, 400);
  assert.match(badEnv.json.error, /Invalid env name/);

  const added = await call("POST", "/api/mcp/servers", { label: "Echo", command: process.execPath, args: ["--stdio"], envNames: [ENV_NAME] });
  assert.equal(added.status, 200, added.text);
  const id = added.json.server.id as string;
  assert.equal(added.json.server.state, "stopped");
  assert.equal(added.json.server.approved, false);
  assert.equal(added.json.server.enabled, false);

  const early = await call("POST", `/api/mcp/servers/${id}/start`);
  assert.equal(early.status, 409);
  assert.match(early.json.error, /not approved/);
  assert.equal(procs.length, 0, "nothing spawned before approval");

  // The approval must name the exact version the owner reviewed.
  const listed = (await call("GET", "/api/mcp/servers")).json.servers[0];
  assert.match(listed.hash, /^[0-9a-f]{64}$/, "the current hash is listed");
  assert.match(listed.approvalText, /Command: .*--stdio/);
  assert.match(listed.approvalText, /Network: off/);
  assert.match(listed.approvalText, /Resolved program: /);
  const noHash = await call("POST", `/api/mcp/servers/${id}/approve`, {});
  assert.equal(noHash.status, 400, "an approval without the reviewed hash is refused");
  const wrongHash = await call("POST", `/api/mcp/servers/${id}/approve`, { hash: "0".repeat(64) });
  assert.equal(wrongHash.status, 409);
  assert.match(wrongHash.json.error, /changed since you reviewed it/);
  assert.equal((await call("GET", "/api/mcp/servers")).json.servers[0].approved, false, "still unapproved");

  const approved = await call("POST", `/api/mcp/servers/${id}/approve`, { hash: listed.hash });
  assert.equal(approved.status, 200, approved.text);
  assert.match(approved.json.approvalText, /Resolved program: /);
  assert.equal(approved.json.commandLine, `${process.execPath} --stdio`);
  assert.equal(approved.json.network, false);
  assert.match(approved.json.approvalText, /Network: off/);
  assert.deepEqual(approved.json.envNames, [ENV_NAME]);
  assert.equal(approved.json.server.approved, true);
  assert.equal(approved.json.server.enabled, true);

  const started = await call("POST", `/api/mcp/servers/${id}/start`);
  assert.equal(started.status, 200, started.text);
  assert.equal(started.json.server.state, "running");
  assert.equal(started.json.server.toolCount, 1);
  assert.equal(procs.length, 1);

  const list = await call("GET", "/api/mcp/servers");
  assert.equal(list.json.servers[0].state, "running");
  assert.ok(!list.text.includes(ENV_VALUE), "no environment value leaves the daemon");

  const stopped = await call("POST", `/api/mcp/servers/${id}/stop`);
  assert.equal(stopped.status, 200);
  assert.equal(stopped.json.server.state, "stopped");
  assert.ok(procs[0]?.killed);

  assert.equal((await call("POST", `/api/mcp/servers/${id}/start`)).status, 200, "a stopped server starts again");
  const all = await call("POST", "/api/mcp/stop-all");
  assert.equal(all.status, 200);
  assert.deepEqual(all.json.servers.map((s: { state: string }) => s.state), ["stopped"]);

  assert.equal((await call("POST", "/api/mcp/servers/nope1234/start")).status, 404);
  assert.equal((await call("POST", `/api/mcp/servers/${id}/unknown`)).status, 404);

  const removed = await call("DELETE", `/api/mcp/servers/${id}`);
  assert.equal(removed.status, 200);
  assert.deepEqual((await call("GET", "/api/mcp/servers")).json.servers, []);
  assert.equal((await call("DELETE", `/api/mcp/servers/${id}`)).status, 404);
});

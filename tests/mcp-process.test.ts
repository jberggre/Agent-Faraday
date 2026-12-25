// Runs the fake echo server through createMcpClient and spawnMcpProcess (bubblewrap).
// Refusal cases need no sandbox and always run. Cases that need a real sandbox skip with a reason.
import test from "node:test";
import assert from "node:assert/strict";
import { copyFileSync, mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { createServer, type Server } from "node:http";
import { randomUUID } from "node:crypto";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { createMcpClient, type McpClient, type McpSpec } from "../packages/kernel/src/mcpClient.ts";
import { approvalFacts } from "../packages/kernel/src/mcpPolicy.ts";
import { spawnMcpProcess, type McpSpawnOptions } from "../apps/sys/src/mcpProcess.ts";
import { probeSandbox, type SandboxProbe } from "../apps/sys/src/index.ts";
import { tempDir } from "./helpers.ts";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
// The sandbox hides the owner's home, and this repo lives under it, so the fixture is copied outside home.
const FAKE_SOURCE = fileURLToPath(new URL("./helpers/fake-mcp-echo.mjs", import.meta.url));
const FIXTURE_DIR = mkdtempSync(join("/var/tmp", "faraday-mcp-fixture-"));
const FAKE = join(FIXTURE_DIR, "fake-mcp-echo.mjs");
copyFileSync(FAKE_SOURCE, FAKE);
process.on("exit", () => rmSync(FIXTURE_DIR, { recursive: true, force: true }));
const PROOF: SandboxProbe = await probeSandbox();
const SKIP = PROOF.proven ? false : "bubblewrap is not proven on this machine";

const ECHO_SPEC: McpSpec = { command: process.execPath, args: [FAKE], envNames: [] };

// approvedHash is filled in per spec by clientFor; direct calls below only exercise refusals that come first.
function optionsFor(workspaceRoot: string, extra: Partial<McpSpawnOptions> = {}): McpSpawnOptions {
  return { workspaceRoot, passEnv: {}, proof: PROOF, approvedHash: "", ...extra };
}

function clientFor(spec: McpSpec, opts: McpSpawnOptions): McpClient {
  return createMcpClient({
    spec,
    spawn: (s) => spawnMcpProcess(s, { ...opts, approvedHash: approvalFacts({ ...s, network: opts.network === true, localAddresses: opts.localAddresses }).hash }),
  });
}

async function waitFor(check: () => boolean, ms = 5000): Promise<void> {
  const started = Date.now();
  while (!check()) {
    if (Date.now() - started > ms) throw new Error("timed out waiting for the server");
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
}

function envLine(client: McpClient): string[] {
  const line = client.stderrTail().split("\n").find((l) => l.startsWith("ENV "));
  return line === undefined ? [] : (JSON.parse(line.slice(4)) as string[]);
}

function processesWithMarker(marker: string): number {
  let count = 0;
  for (const entry of readdirSync("/proc")) {
    if (!/^\d+$/.test(entry)) continue;
    try {
      if (readFileSync(`/proc/${entry}/cmdline`, "utf8").includes(marker)) count++;
    } catch {
      // process ended while reading
    }
  }
  return count;
}

test("the sandboxed server lists its tool and answers a call", { skip: SKIP }, async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const client = clientFor(ECHO_SPEC, optionsFor(tmp.dir));
  t.after(() => client.stop());
  const started = await client.start();
  assert.equal(started.ok, true, started.reason);
  assert.deepEqual(started.tools.map((tool) => tool.name), ["echo"]);
  const result = await client.callTool("echo", { text: "hello sandbox" });
  assert.deepEqual(result, { ok: true, text: "hello sandbox", truncated: false });
});

test("refuses to start when the sandbox is not proven, and starts nothing", (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const unproven: SandboxProbe = { backend: "bwrap-missing", proven: false, detail: "bwrap executable not found", checks: [] };
  assert.throws(() => spawnMcpProcess(ECHO_SPEC, optionsFor(tmp.dir, { proof: unproven })), /not proven/);
});

test("refuses freebuff and deepai specs before anything is spawned", (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const opts = optionsFor(tmp.dir);
  assert.throws(() => spawnMcpProcess({ command: "freebuff", args: [], envNames: [] }, opts), /banned term "freebuff"/);
  assert.throws(() => spawnMcpProcess({ command: "node", args: ["deepai-server.js"], envNames: [] }, opts), /banned term "deepai"/);
  assert.throws(() => spawnMcpProcess({ command: "/opt/DeepAI/run", args: [], envNames: [] }, opts), /banned term "deepai"/);
});

test("refuses an empty command and a malformed env name", (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const opts = optionsFor(tmp.dir);
  assert.throws(() => spawnMcpProcess({ command: " ", args: [], envNames: [] }, opts), /Command must not be empty/);
  assert.throws(() => spawnMcpProcess({ command: "node", args: [], envNames: ["A=B"] }, opts), /Invalid env name/);
});

test("only the env names listed in the spec reach the server", { skip: SKIP }, async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  process.env.FARADAY_TEST_BLOCK = "blocked-value";
  t.after(() => delete process.env.FARADAY_TEST_BLOCK);
  const spec: McpSpec = { command: process.execPath, args: [FAKE], envNames: ["FARADAY_TEST_PASS"] };
  const client = clientFor(spec, optionsFor(tmp.dir, {
    passEnv: { FARADAY_TEST_PASS: "allowed-value", FARADAY_TEST_BLOCK: "blocked-value" },
  }));
  t.after(() => client.stop());
  const started = await client.start();
  assert.equal(started.ok, true, started.reason);
  await waitFor(() => client.stderrTail().includes("ENV "));
  assert.deepEqual(envLine(client), ["FARADAY_TEST_PASS"]);
  assert.equal(client.stderrTail().includes("blocked-value"), false);
});

async function withLocalServer(t: { after(fn: () => void): void }): Promise<string> {
  const server: Server = createServer((_req, res) => res.end("ok"));
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
  t.after(() => server.close());
  const address = server.address();
  if (address === null || typeof address === "string") throw new Error("no port");
  return `http://127.0.0.1:${address.port}/`;
}

test("network is off by default and on only when asked", { skip: SKIP }, async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const url = await withLocalServer(t);
  process.env.FARADAY_TEST_URL = url;
  t.after(() => delete process.env.FARADAY_TEST_URL);
  const spec: McpSpec = { command: process.execPath, args: [FAKE], envNames: ["FARADAY_TEST_URL"] };

  const closed = clientFor(spec, optionsFor(tmp.dir, { passEnv: { FARADAY_TEST_URL: url } }));
  t.after(() => closed.stop());
  assert.equal((await closed.start()).ok, true);
  await waitFor(() => closed.stderrTail().includes("NET "));
  assert.match(closed.stderrTail(), /NET denied/);
  closed.stop();

  const open = clientFor(spec, optionsFor(tmp.dir, { network: true, passEnv: { FARADAY_TEST_URL: url } }));
  t.after(() => open.stop());
  assert.equal((await open.start()).ok, true);
  await waitFor(() => open.stderrTail().includes("NET "));
  // With network on it gets the internet, not this computer.
  assert.match(open.stderrTail(), /NET denied/);
  open.stop();

  const localAddresses = [new URL(url).host];
  const allowed = clientFor(spec, optionsFor(tmp.dir, { network: true, localAddresses, passEnv: { FARADAY_TEST_URL: url } }));
  t.after(() => allowed.stop());
  assert.equal((await allowed.start()).ok, true);
  await waitFor(() => allowed.stderrTail().includes("NET "));
  assert.match(allowed.stderrTail(), /NET ok/);
});

test("kill ends the whole process group, children included", { skip: SKIP }, async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const marker = `fake-mcp-${randomUUID()}`;
  const spec: McpSpec = { command: process.execPath, args: [FAKE, `--grandchild=${marker}`], envNames: [] };
  const client = clientFor(spec, optionsFor(tmp.dir));
  t.after(() => client.stop());
  assert.equal((await client.start()).ok, true);
  await waitFor(() => processesWithMarker(marker) >= 2);
  client.stop();
  const started = Date.now();
  while (processesWithMarker(marker) > 0 && Date.now() - started < 3000) {
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  assert.equal(processesWithMarker(marker), 0);
});

test("the spawn module checks the spec before spawning and names no banned tool", () => {
  const source = readFileSync(join(ROOT, "apps", "sys", "src", "mcpProcess.ts"), "utf8");
  const check = source.indexOf("checkSpec(");
  const spawnCall = source.search(/\bspawn\(/);
  assert.ok(check > 0, "mcpProcess.ts calls checkSpec");
  assert.ok(spawnCall > check, "checkSpec runs before spawn");
  assert.doesNotMatch(source, /freebuff|deepai/i);
});

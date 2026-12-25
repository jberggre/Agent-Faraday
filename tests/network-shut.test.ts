// A command or plugin with network on reaches the internet through Faraday's way out. It does not share this
// computer's network, so this computer and the local network are not there, except an address the owner allowed.

import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { probeSandbox, runCommand, spawnCommand } from "../apps/sys/src/index.ts";
import { openWayOut } from "../apps/sys/src/wayOut.ts";
import { publicTarget } from "../apps/sys/src/egress.ts";
import { tempDir } from "./helpers.ts";
import { addressProblem, specHash } from "../packages/kernel/src/mcpPolicy.ts";
import { approvalText } from "../packages/kernel/src/mcpManager.ts";
import { runProcessForTest } from "./helpers/wayOutRun.ts";

const proven = (await probeSandbox()).proven;

async function local(t: { after(fn: () => unknown): void }) {
  const server = createServer((_req, res) => res.end("from this computer"));
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  t.after(() => void (server.closeAllConnections(), server.close()));
  return (server.address() as { port: number }).port;
}

test("a networked command does not reach this computer, straight or through the proxy", async (t) => {
  if (!proven) return t.skip("bubblewrap is not proven here");
  const tmp = tempDir();
  t.after(() => tmp.cleanup());
  const port = await local(t);
  const command = `curl -s -m 3 --noproxy '*' http://127.0.0.1:${port}/; echo "straight $?"; curl -s -m 5 -w ' %{http_code}' --noproxy '' http://127.0.0.1:${port}/ --proxy "$HTTP_PROXY"; echo; test -n "$HTTPS_PROXY" && echo proxied`;
  const result = await runCommand({ workspaceRoot: tmp.dir, command, network: true, timeoutMs: 30_000 });
  assert.doesNotMatch(result.stdout, /from this computer/, result.stdout);
  assert.match(result.stdout, /straight 7/);
  assert.match(result.stdout, /403/);
  assert.match(result.stdout, /proxied/);
});

test("a server a networked command starts can still be opened from this computer", async (t) => {
  if (!proven) return t.skip("bubblewrap is not proven here");
  const tmp = tempDir();
  const free = createServer();
  await new Promise<void>((done) => free.listen(0, "127.0.0.1", done));
  const port = (free.address() as { port: number }).port;
  await new Promise((done) => free.close(done));
  const handle = await spawnCommand({ workspaceRoot: tmp.dir, command: `echo from-the-sandbox > index.html; exec python3 -m http.server ${port} --bind 127.0.0.1`, network: true });
  t.after(async () => {
    handle.stop();
    await new Promise((done) => setTimeout(done, 300));
    tmp.cleanup();
  });
  let text = "";
  for (let i = 0; i < 50 && !text; i++) {
    await new Promise((done) => setTimeout(done, 100));
    text = await fetch(`http://127.0.0.1:${port}/index.html`).then((r) => r.text(), () => "");
  }
  assert.equal(text, "from-the-sandbox\n", handle.logs());
  handle.stop();
  for (let i = 0; i < 40 && text; i++) {
    await new Promise((done) => setTimeout(done, 100));
    text = await fetch(`http://127.0.0.1:${port}/index.html`).then((r) => r.text(), () => "");
  }
  assert.equal(text, "", "the port is let go when the program stops");
});

test("an address the owner allowed is reached, and only that one", async (t) => {
  if (!proven) return t.skip("bubblewrap is not proven here");
  const allowed = await local(t);
  const other = await local(t);
  const way = openWayOut({ allow: [`127.0.0.1:${allowed}`] });
  t.after(() => way.close());
  const out = await runProcessForTest(way, `curl -s -m 5 --noproxy '*' http://127.0.0.1:${allowed}/; echo; curl -s -m 3 --noproxy '*' http://127.0.0.1:${other}/; echo "other $?"`);
  assert.match(out, /from this computer/);
  assert.match(out, /other 7/);
});

test("the way out lets a listed local address through, by name and port", async () => {
  const resolveHost = async () => ["10.0.2.9"];
  assert.equal(await publicTarget("printer.lan", { resolveHost }), null);
  assert.equal(await publicTarget("printer.lan", { resolveHost, allow: ["printer.lan:8883"], port: 8883 }), "10.0.2.9");
  assert.equal(await publicTarget("printer.lan", { resolveHost, allow: ["printer.lan:8883"], port: 80 }), null);
});

test("a plugin's allowed addresses are part of what the owner approves, and nothing else changes old approvals", () => {
  const spec = { command: "node", args: ["x.js"], envNames: [], network: true, resolvedPath: "/usr/bin/node" };
  assert.equal(specHash(spec), specHash({ ...spec, localAddresses: [] }));
  assert.notEqual(specHash(spec), specHash({ ...spec, localAddresses: ["127.0.0.1:11434"] }));
  assert.match(approvalText({ command: "node", args: [], network: true, localAddresses: ["127.0.0.1:11434"] }, "/usr/bin/node"), /May also reach.*127\.0\.0\.1:11434/);
  assert.equal(addressProblem(["127.0.0.1:11434", "printer.lan:80"]), null);
  for (const bad of ["127.0.0.1", "http://x:1", "x:99999", "*:80"]) assert.ok(addressProblem([bad]), bad);
});

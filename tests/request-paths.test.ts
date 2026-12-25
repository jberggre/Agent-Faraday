// The checks and the routes must read an address the same way, or a double slash walks past a check.
import assert from "node:assert/strict";
import { connect } from "node:net";
import { test } from "node:test";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { tempDir } from "./helpers.ts";

/** Sends the request line exactly as written, so no client tidies it first. */
function raw(port: number, method: string, target: string, key: string | null): Promise<number> {
  return new Promise((resolve, reject) => {
    const socket = connect(port, "127.0.0.1", () => {
      const auth = key ? `Authorization: Bearer ${key}\r\n` : "";
      socket.write(`${method} ${target} HTTP/1.1\r\nHost: 127.0.0.1:${port}\r\n${auth}Content-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}`);
    });
    let out = "";
    socket.on("data", (chunk) => (out += chunk.toString("latin1")));
    socket.on("end", () => resolve(Number(out.split(" ")[1])));
    socket.on("error", reject);
  });
}

/** Odd spellings of one path. */
function spellings(path: string, port: number): string[] {
  const parts = path.slice(1).split("/");
  const out = new Set<string>();
  const join = (seps: string[], names = parts) => names.map((name, i) => `${seps[i] ?? "/"}${name}`).join("");
  const seps = parts.map(() => "/");
  parts.forEach((name, i) => {
    for (const sep of ["//", "///", "\\", "/\\", "%2F", "%2f", "%5C", "/./", "/%2e/", "/x/../", "/x/%2E%2e/"]) out.add(join(seps.map((s, j) => (i === j ? sep : s))));
    const code = `%${name.charCodeAt(0).toString(16)}`;
    for (const odd of [code + name.slice(1), name.toUpperCase(), `${name};x`, `${name}%00`, `${name}\0`, `${name}%20`, `${name}.`]) out.add(join(seps, parts.map((p, j) => (i === j ? odd : p))));
  });
  for (const tail of ["/", "//", "/.", "/x/..", "/%2e", "?a=//", "#x", ";x", "%00"]) out.add(path + tail);
  for (const head of [`http://127.0.0.1:${port}`, "http://example.com", "//127.0.0.1", "//", "/", "\\", "/.."]) out.add(head + path);
  out.delete(path);
  return [...out];
}

test("no spelling of an owner-only address works without this computer's own key", async (t) => {
  const tmp = tempDir("request-paths-");
  const saved = process.env.PATH;
  process.env.PATH = "/nonexistent";
  const server = await createFaradayServer({ dataDir: tmp.dir, port: 0, seedSample: false, startScheduler: false });
  t.after(async () => { process.env.PATH = saved; await server.close(); tmp.cleanup(); });
  const { port, service } = server;
  const device = service.registry.createPairing("phone").token;
  const victim = service.registry.createPairing("tablet").device.id;
  const state = () => JSON.stringify([service.store.getMeta("devices"), service.browser.status(), service.connections.linker.status("claude")]);
  const before = state();

  const ownerOnly: Array<[string, string]> = [
    ["POST", `/api/devices/${victim}/revoke`],
    ["POST", "/api/devices/pair"],
    ["POST", "/api/enter/code"],
    ["POST", "/api/link/claude/start"],
    ["POST", "/api/pictures/settings"],
    ["POST", "/api/pictures/workflow"],
    ["PUT", "/api/browser"],
    ["POST", "/api/browser/open"],
  ];
  const through: string[] = [];
  for (const [method, path] of ownerOnly) {
    assert.equal(await raw(port, method, path, device), 403, `${method} ${path}`);
    assert.equal(await raw(port, method, path, null), 401, `${method} ${path}`);
    for (const target of spellings(path, port)) {
      for (const [who, key] of [["device", device], ["no key", null]] as const) {
        const status = await raw(port, method, target, key);
        if (status < 300) through.push(`${who} ${method} ${JSON.stringify(target)} ${status}`);
      }
    }
  }
  assert.deepEqual(through, []);
  assert.equal(state(), before);
});

test("an address that could be read two ways is refused for every key, and the plain one still works", async (t) => {
  const tmp = tempDir("request-paths-");
  const server = await createFaradayServer({ dataDir: tmp.dir, port: 0, seedSample: false, startScheduler: false });
  t.after(async () => { await server.close(); tmp.cleanup(); });
  const { port, token } = server;
  assert.equal(await raw(port, "GET", "/api/health", token), 200);
  assert.equal(await raw(port, "GET", "/api/health?x=//a/../%2f", token), 200);
  const odd = ["/api//health", "//api/health", "/api/health/", "/api/./health", "/api/x/../health", "/api/%2e/health", "/api\\health", "/api%2Fhealth", "/api/health%00", "/api/health#x", `http://127.0.0.1:${port}/api/health`, "/..%2f..%2fetc/passwd", "/assets/../index.html", "*"];
  for (const target of odd) assert.equal(await raw(port, "GET", target, token), 400, target);
});

// The owner's switches over the daemon: off at first, and only this computer's key may change them.
import assert from "node:assert/strict";
import { rmSync } from "node:fs";
import { dirname } from "node:path";
import { test } from "node:test";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { tempDir } from "./helpers.ts";

test("the browser is off until switched on, and Faraday turns its own browser away", async (t) => {
  const tmp = tempDir();
  const server = await createFaradayServer({ dataDir: `${tmp.dir}/data`, port: 0, seedSample: false });
  t.after(async () => {
    await server.close();
    rmSync(dirname(`${tmp.dir}/data`), { recursive: true, force: true });
  });
  const ask = (method: string, headers: Record<string, string> = {}, body?: unknown) =>
    fetch(`${server.url}api/browser`, { method, headers: { authorization: `Bearer ${server.token}`, ...headers }, body: body ? JSON.stringify(body) : undefined });
  assert.equal(((await (await ask("GET")).json()) as { browser: { enabled: boolean } }).browser.enabled, false);
  assert.equal(((await (await ask("PUT", {}, { enabled: true })).json()) as { browser: { enabled: boolean } }).browser.enabled, true);
  assert.equal((await ask("GET", { "x-faraday-browser": "1" })).status, 403);
  assert.equal((await ask("PUT", { authorization: "Bearer wrong" }, { enabled: false })).status, 401);
});

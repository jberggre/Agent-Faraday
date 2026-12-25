import assert from "node:assert/strict";
import { request } from "node:http";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, test } from "node:test";
import { createFaradayServer, parseAllowedHosts } from "../apps/daemon/src/server.ts";

const cleanups: Array<() => Promise<void> | void> = [];

afterEach(async () => {
  delete process.env.FARADAY_ALLOWED_HOSTS;
  while (cleanups.length > 0) {
    const fn = cleanups.pop()!;
    await fn();
  }
});

function httpGet(port: number, path: string, headers: Record<string, string>): Promise<{ status: number; body: string }> {
  return new Promise((resolve, reject) => {
    const req = request({ hostname: "127.0.0.1", port, path, method: "GET", headers }, (res) => {
      const chunks: Buffer[] = [];
      res.on("data", (chunk) => chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)));
      res.on("end", () => resolve({ status: res.statusCode ?? 0, body: Buffer.concat(chunks).toString("utf8") }));
    });
    req.on("error", reject);
    req.end();
  });
}

async function startTestServer(allowedHosts?: string) {
  if (allowedHosts !== undefined) process.env.FARADAY_ALLOWED_HOSTS = allowedHosts;
  else delete process.env.FARADAY_ALLOWED_HOSTS;
  const dataDir = mkdtempSync(join(tmpdir(), "faraday-m2-auth-"));
  const server = await createFaradayServer({
    dataDir,
    port: 0,
    host: "127.0.0.1",
    seedSample: false,
    startScheduler: false,
    allowSharedDataDir: true,
  });
  cleanups.push(async () => {
    await server.close();
    rmSync(dataDir, { recursive: true, force: true });
  });
  return server;
}

test("parseAllowedHosts strips ports, lowercases, and ignores wildcards", () => {
  const hosts = parseAllowedHosts("Faraday.TailNet.ts.net:443, *.evil.ts.net, *, phone-1.tailnet.ts.net, ");
  assert.deepEqual([...hosts].sort(), ["faraday.tailnet.ts.net", "phone-1.tailnet.ts.net"]);
  assert.equal(parseAllowedHosts(undefined).size, 0);
});

test("Host check allows exact FARADAY_ALLOWED_HOSTS and rejects unknown hosts and wildcards", async () => {
  const server = await startTestServer("faraday.tailnet.ts.net:443, *.wildcard.ts.net");
  const auth = { Authorization: `Bearer ${server.token}` };

  const allowed = await httpGet(server.port, "/api/health", { ...auth, Host: "FARADAY.tailnet.ts.net:3213" });
  assert.equal(allowed.status, 200);

  const allowedNoPort = await httpGet(server.port, "/api/health", { ...auth, Host: "faraday.tailnet.ts.net" });
  assert.equal(allowedNoPort.status, 200);

  const unknown = await httpGet(server.port, "/api/health", { ...auth, Host: "evil.example.com" });
  assert.equal(unknown.status, 403);

  const wildcardSub = await httpGet(server.port, "/api/health", { ...auth, Host: "foo.wildcard.ts.net" });
  assert.equal(wildcardSub.status, 403);
});

test("paired device token hashes secret, authenticates API, and fails after revocation", async () => {
  const server = await startTestServer("faraday.tailnet.ts.net");
  const pairing = server.service.registry.createPairing("my-phone-fold", "phone");
  assert.ok(pairing.token.length >= 20);
  assert.ok(pairing.note.toLowerCase().includes("tailscale serve"));

  // Plaintext token must never be stored in devices meta
  const rawDevices = server.service.store.getMeta("devices") ?? "";
  assert.equal(rawDevices.includes(pairing.token), false);
  const parsedDevices = JSON.parse(rawDevices) as Array<{ id: string; tokenHash?: string }>;
  const stored = parsedDevices.find((d) => d.id === pairing.device.id);
  assert.ok(stored?.tokenHash && /^[a-f0-9]{64}$/.test(stored.tokenHash));

  // Public pairing response must not leak tokenHash
  assert.equal("tokenHash" in pairing.device, false);

  // Valid paired device token authenticates /api/ledger/pools over allowed Tailscale host
  const okRes = await httpGet(server.port, "/api/ledger/pools", {
    Host: "faraday.tailnet.ts.net",
    Authorization: `Bearer ${pairing.token}`,
  });
  assert.equal(okRes.status, 200);

  // Wrong token returns 401
  const badRes = await httpGet(server.port, "/api/ledger/pools", {
    Host: "faraday.tailnet.ts.net",
    Authorization: "Bearer wrong-token",
  });
  assert.equal(badRes.status, 401);

  // Revoke immediately blocks token
  server.service.registry.revokeDevice(pairing.device.id);
  const revokedRes = await httpGet(server.port, "/api/ledger/pools", {
    Host: "faraday.tailnet.ts.net",
    Authorization: `Bearer ${pairing.token}`,
  });
  assert.equal(revokedRes.status, 401);
});

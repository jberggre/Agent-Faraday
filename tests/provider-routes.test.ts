// Provider routes over HTTP: auth, catalog presence only, write-only key save, audit never holds the key,
// add with a 400 reason, and a test call that reports "needs sign-in" on a 401 from a fake upstream on 127.0.0.1.
import test from "node:test";
import assert from "node:assert/strict";
import { createServer, type Server } from "node:http";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { createFaradayServer, type FaradayServer } from "../apps/daemon/src/server.ts";
import { clearNeedsSignIn } from "../packages/kernel/src/models.ts";
import { SecretStore } from "../packages/kernel/src/secrets/secretStore.ts";
import { tempDir } from "./helpers.ts";

const TOKEN = "provider-route-token";
const GOOD_KEY = "gsk_example_route_123";
const WRONG_KEY = "gsk_example_route_999";

function startUpstream(): Promise<{ server: Server; port: number }> {
  const server = createServer((req, res) => {
    req.resume();
    req.on("end", () => {
      const ok = req.headers.authorization === `Bearer ${GOOD_KEY}`;
      res.writeHead(ok ? 200 : 401, { "content-type": "application/json" });
      res.end(JSON.stringify(ok ? { choices: [{ message: { content: "ok" } }] } : { error: "bad key" }));
    });
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      resolve({ server, port: typeof address === "object" && address ? address.port : 0 });
    });
  });
}

test("provider routes: auth, write-only key, audit redaction, add, and needs sign-in on 401", async (t) => {
  const tmp = tempDir();
  const webDist = join(tmp.dir, "web");
  mkdirSync(webDist, { recursive: true });
  const upstream = await startUpstream();
  const running: FaradayServer = await createFaradayServer({
    dataDir: join(tmp.dir, "data"),
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: TOKEN,
    webDist,
  });
  t.after(async () => {
    clearNeedsSignIn("groq");
    const closed = running.close();
    running.server.closeAllConnections?.();
    upstream.server.closeAllConnections?.();
    await closed;
    await new Promise<void>((resolve) => upstream.server.close(() => resolve()));
    tmp.cleanup();
  });

  const base = running.url.replace(/\/$/, "");
  const headers = { authorization: `Bearer ${TOKEN}`, "content-type": "application/json" };
  const call = async (method: string, path: string, body?: unknown) => {
    const res = await fetch(`${base}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    const text = await res.text();
    return { status: res.status, json: text ? (JSON.parse(text) as Record<string, any>) : {}, text };
  };

  assert.equal((await fetch(`${base}/api/providers/catalog`)).status, 401, "no token, no access");
  assert.equal((await fetch(`${base}/api/providers/groq/secret`, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ value: GOOD_KEY }) })).status, 401);

  const catalog = await call("GET", "/api/providers/catalog");
  assert.equal(catalog.status, 200, catalog.text);
  const groq = catalog.json.providers.find((p: { id: string }) => p.id === "groq");
  assert.deepEqual([groq.added, groq.hasSecret], [false, false]);
  assert.ok(!catalog.text.includes("gsk_"));

  const saved = await call("PUT", "/api/providers/groq/secret", { value: `  "${GOOD_KEY}"\n` });
  assert.equal(saved.status, 200, saved.text);
  assert.ok(!saved.text.includes(GOOD_KEY), "save response never echoes the key");
  assert.equal((await call("PUT", "/api/providers/nope/secret", { value: GOOD_KEY })).status, 404);
  assert.equal((await call("PUT", "/api/providers/groq/secret", { value: 42 })).status, 400);

  const after = await call("GET", "/api/providers/catalog");
  assert.equal(after.json.providers.find((p: { id: string }) => p.id === "groq").hasSecret, true);
  assert.ok(!after.text.includes(GOOD_KEY), "catalog never returns the key");
  const audit = await call("GET", "/api/audit");
  assert.ok(audit.text.includes("secret saved for groq"));
  assert.ok(!audit.text.includes(GOOD_KEY), "audit never holds the key");

  const addedCloudflare = await call("POST", "/api/providers/cloudflare/add", {});
  assert.equal(addedCloudflare.status, 400);
  const addedOpenrouter = await call("POST", "/api/providers/openrouter/add", { model: "example-model" });
  assert.equal(addedOpenrouter.status, 200);
  assert.ok(running.service.config.config.models.providers.some((p) => p.id === "openrouter"));

  const openrouterKey = "sk-or-v1-example-pasted-key-123";
  const savedOpenrouter = await call("PUT", "/api/providers/openrouter/secret", { value: openrouterKey });
  assert.equal(savedOpenrouter.status, 200, savedOpenrouter.text);
  assert.equal(savedOpenrouter.json.hasSecret, true);
  assert.ok(!savedOpenrouter.text.includes(openrouterKey), "save response never echoes the key");

  // Point groq at the fake upstream so the test call never reaches the internet.
  const fakeBase = `http://127.0.0.1:${upstream.port}/v1`;
  const others = running.service.config.config.models.providers.filter((p) => p.id !== "groq");
  running.service.config.updateModels({
    providers: [...others, { id: "groq", label: "Groq", kind: "openai", baseUrl: fakeBase, model: "m", apiKeyEnv: "FARADAY_ROUTE_NOT_SET", secretId: "groq", private: false }],
  });

  const ok = await call("POST", "/api/providers/groq/test");
  assert.equal(ok.json.ok, true);
  assert.equal(ok.json.status, "ok");

  await call("PUT", "/api/providers/groq/secret", { value: WRONG_KEY });
  const rejected = await call("POST", "/api/providers/groq/test");
  assert.equal(rejected.json.ok, false);
  assert.equal(rejected.json.status, "needs sign-in");
  assert.ok(!rejected.text.includes(WRONG_KEY) && !rejected.text.includes(GOOD_KEY));

  await call("PUT", "/api/providers/groq/secret", { value: GOOD_KEY });
  const recovered = await call("POST", "/api/providers/groq/test");
  assert.equal(recovered.json.status, "ok", "a new key clears needs sign-in");

  const removed = await call("DELETE", "/api/providers/groq/secret");
  assert.equal(removed.status, 200);
  assert.equal(new SecretStore(running.service.dataDir).has("groq"), false);
});

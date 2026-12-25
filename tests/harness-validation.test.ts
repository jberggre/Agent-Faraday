// Server-side validation of harness settings: the shared validator, the
// service guard and the PUT /api/harness route all refuse bad values, and a
// refused patch never changes the stored settings.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { DEFAULT_HARNESS, FULL_ACCESS_PHRASE, HARNESS_NUMBER_LIMITS, validateHarnessPatch } from "@faraday/protocol";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import type { FaradayServer } from "../apps/daemon/src/server.ts";
import { makeService, tempDir } from "./helpers.ts";

test("validateHarnessPatch accepts defaults and every shared limit edge", () => {
  assert.deepEqual(validateHarnessPatch({ ...DEFAULT_HARNESS }), []);
  for (const [key, limit] of Object.entries(HARNESS_NUMBER_LIMITS)) {
    assert.deepEqual(validateHarnessPatch({ [key]: limit.min }), [], `${key} at min`);
    assert.deepEqual(validateHarnessPatch({ [key]: limit.max }), [], `${key} at max`);
    assert.equal(validateHarnessPatch({ [key]: limit.max + 1 }).length, 1, `${key} above max`);
    assert.equal(validateHarnessPatch({ [key]: limit.min - 1 }).length, 1, `${key} below min`);
    assert.equal(validateHarnessPatch({ [key]: "7" }).length, 1, `${key} as text`);
    assert.equal(validateHarnessPatch({ [key]: Number.NaN }).length, 1, `${key} as NaN`);
  }
});

test("validateHarnessPatch refuses fractions for whole-number fields and unknown keys", () => {
  assert.equal(validateHarnessPatch({ maxSteps: 2.5 }).length, 1);
  assert.deepEqual(validateHarnessPatch({ compactionThreshold: 0.25 }), []);
  assert.equal(validateHarnessPatch({ shellAccess: true }).length, 1);
});

test("validateHarnessPatch checks enumerated options and booleans", () => {
  assert.deepEqual(validateHarnessPatch({ defaultMode: "review", defaultRoute: "private", defaultAccess: "auto" }), []);
  assert.equal(validateHarnessPatch({ defaultMode: "yolo" }).length, 1);
  assert.equal(validateHarnessPatch({ defaultRoute: "cloud" }).length, 1);
  assert.equal(validateHarnessPatch({ defaultAccess: "bypass" }).length, 1);
  assert.equal(validateHarnessPatch({ notifications: "yes" }).length, 1);
});

test("service refuses an invalid harness patch and keeps the stored settings", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const before = env.service.config.config.harness;
  assert.throws(() => env.service.updateHarness({ maxSteps: 0 }), /maxSteps must be from 1 to 60/);
  assert.throws(() => env.service.updateHarness({ defaultMode: "turbo" as never }), /defaultMode must be one of/);
  assert.deepEqual(env.service.config.config.harness, before);
  assert.throws(() => env.service.updateHarness({ defaultAccess: "full" }), /Type exactly/);
  assert.equal(env.service.config.config.harness.defaultAccess, "ask");
  assert.ok(FULL_ACCESS_PHRASE.length > 0);
  const ok = env.service.updateHarness({ maxSteps: 12, defaultAccess: "auto" });
  assert.equal(ok.maxSteps, 12);
  assert.equal(ok.defaultAccess, "auto");
});

test("PUT /api/harness returns 400 for bad values and stores nothing", async (t) => {
  const tmp = tempDir();
  const webDist = join(tmp.dir, "web");
  mkdirSync(webDist, { recursive: true });
  writeFileSync(join(webDist, "index.html"), "<!doctype html><html><head><title>Faraday</title></head><body><div id=\"root\"></div></body></html>", "utf8");
  const running: FaradayServer = await createFaradayServer({
    dataDir: join(tmp.dir, "data"),
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: "harness-token-456",
    webDist,
  });
  t.after(async () => {
    const closed = running.close();
    running.server.closeAllConnections?.();
    await closed;
    tmp.cleanup();
  });
  const base = running.url.replace(/\/$/, "");
  const headers = { authorization: "Bearer harness-token-456", "content-type": "application/json" };
  const put = (body: unknown) => fetch(`${base}/api/harness`, { method: "PUT", headers, body: JSON.stringify(body) });

  const bad = [
    { patch: { maxSteps: 999 } },
    { patch: { compactionThreshold: 0.95 } },
    { patch: { helperConcurrency: 0 } },
    { patch: { defaultRoute: "cloud" } },
    { patch: { defaultAccess: "full" } },
    { patch: { defaultAccess: "full" }, confirmFull: "wrong phrase" },
    { patch: { turnTimeoutMs: "fast" } },
    { maxSteps: 3.5 },
  ];
  for (const body of bad) {
    const res = await put(body);
    assert.equal(res.status, 400, JSON.stringify(body));
  }

  const boot = (await (await fetch(`${base}/api/bootstrap`, { headers })).json()) as { config: { harness: typeof DEFAULT_HARNESS } };
  assert.equal(boot.config.harness.maxSteps, DEFAULT_HARNESS.maxSteps);
  assert.equal(boot.config.harness.defaultAccess, "ask");

  const good = await put({ patch: { maxSteps: 15, helperConcurrency: 3 } });
  assert.equal(good.status, 200);
  const flat = await put({ notifications: false });
  assert.equal(flat.status, 200);
  const fullOk = await put({ patch: { defaultAccess: "full" }, confirmFull: FULL_ACCESS_PHRASE });
  assert.equal(fullOk.status, 200);
});

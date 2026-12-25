import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { FaradayService } from "../packages/kernel/src/service.ts";
import { SecretStore } from "../packages/kernel/src/secrets/secretStore.ts";
import { scrubSecrets } from "../packages/kernel/src/secretScrub.ts";
import { saveProviderKey } from "../packages/kernel/src/secrets/secretWiring.ts";

async function openService(dataDir: string): Promise<FaradayService> {
  const svc = new FaradayService({ dataDir, seedSample: false, startScheduler: false });
  await svc.init();
  return svc;
}

test("the gateway reads keys from the secret store in the data folder", async (t) => {
  const dataDir = mkdtempSync(join(tmpdir(), "secret-wiring-"));
  t.after(() => rmSync(dataDir, { recursive: true, force: true }));
  new SecretStore(dataDir).set("groq", "gsk_example_value_123");
  const svc = await openService(dataDir);
  t.after(() => svc.close());
  assert.equal(svc.gateway.deps.keyFor?.("groq", "FARADAY_NOT_SET_ENV_XYZ"), "gsk_example_value_123");
});

test("stored values are redacted from text at startup", async (t) => {
  const dataDir = mkdtempSync(join(tmpdir(), "secret-wiring-"));
  t.after(() => rmSync(dataDir, { recursive: true, force: true }));
  new SecretStore(dataDir).set("groq", "gsk_example_value_123");
  const svc = await openService(dataDir);
  t.after(() => svc.close());
  const out = scrubSecrets("log says gsk_example_value_123 here");
  assert.ok(!out.includes("gsk_example_value_123"));
});

test("saving a key stores it, redacts it, and the gateway sees it", async (t) => {
  const dataDir = mkdtempSync(join(tmpdir(), "secret-wiring-"));
  t.after(() => rmSync(dataDir, { recursive: true, force: true }));
  const svc = await openService(dataDir);
  t.after(() => svc.close());
  saveProviderKey(dataDir, svc.config, "sambanova", "sn_example_value_456");
  assert.equal(svc.gateway.deps.keyFor?.("sambanova", "FARADAY_NOT_SET_ENV_XYZ"), "sn_example_value_456");
  assert.ok(!scrubSecrets("x sn_example_value_456 y").includes("sn_example_value_456"));
});

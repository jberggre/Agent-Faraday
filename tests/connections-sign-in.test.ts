import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { FaradayService } from "../packages/kernel/src/service.ts";
import { SecretStore } from "../packages/kernel/src/secrets/secretStore.ts";
import { clearNeedsSignIn, markNeedsSignIn } from "../packages/kernel/src/models.ts";
import { saveProviderKey } from "../packages/kernel/src/secrets/secretWiring.ts";

const KEY = "gsk_example_value_123";

test("a provider rejected with 401 shows needs sign-in without the key", async (t) => {
  const dataDir = mkdtempSync(join(tmpdir(), "signin-view-"));
  t.after(() => rmSync(dataDir, { recursive: true, force: true }));
  t.after(() => clearNeedsSignIn("signin-test"));
  new SecretStore(dataDir).set("signin-test", KEY);
  const svc = new FaradayService({ dataDir, seedSample: false, startScheduler: false });
  await svc.init();
  t.after(() => svc.close());
  svc.config.config.models.providers.push({
    id: "signin-test",
    label: "Sign-in test",
    kind: "openai",
    baseUrl: "http://127.0.0.1:9/v1",
    model: "test-model",
    apiKeyEnv: "FARADAY_NOT_SET_ENV_XYZ",
    secretId: "signin-test",
    private: false,
  });

  await svc.connections.refreshPassports();
  const before = svc.passports.get("provider", "signin-test");
  assert.equal(before?.status, "experimental");

  markNeedsSignIn("signin-test");
  await svc.connections.refreshPassports();
  const after = svc.passports.get("provider", "signin-test");
  assert.equal(after?.status, "unavailable");
  assert.match(after?.reason ?? "", /needs sign-in/i);
  assert.ok(!JSON.stringify(after).includes(KEY));
  assert.ok(!JSON.stringify(svc.connections.connections()).includes(KEY));

  saveProviderKey(dataDir, svc.config, "signin-test", "gsk_example_value_789");
  await svc.connections.refreshPassports();
  assert.equal(svc.passports.get("provider", "signin-test")?.status, "experimental");
});

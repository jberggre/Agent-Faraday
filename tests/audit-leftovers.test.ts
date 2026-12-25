// Small gaps left by the security audit: reminders and tasks could keep a password, some key shapes were not
// scrubbed from error text, and "privacy": null passed as a usable settings file.
import test from "node:test";
import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { FaradayService } from "../packages/kernel/src/index.ts";
import { scrubSecrets } from "../packages/kernel/src/secretScrub.ts";
import { tempDir } from "./helpers.ts";

test("Google, Slack and fine-grained GitHub keys are scrubbed", () => {
  // Built from pieces so that no scanner takes these made-up values for real ones.
  const keys = ["AIza" + "b".repeat(35), "xoxb-" + "1".repeat(20), "github_pat_" + "c".repeat(30)];
  for (const key of keys) assert.ok(!scrubSecrets(`failed with ${key} here`).includes(key), key.slice(0, 6));
});

test('"privacy": null counts as a damaged settings file', async (t) => {
  const tmp = tempDir();
  const dataDir = join(tmp.dir, "data");
  const start = async () => {
    const service = new FaradayService({ dataDir, seedSample: false, startScheduler: false });
    await service.init();
    return service;
  };
  let service = await start();
  t.after(() => { service.close(); tmp.cleanup(); });
  service.updatePrivacy({ keywords: ["zebra-secret"] });
  service.close();
  writeFileSync(join(dataDir, "config", "faraday.json"), '{ "privacy": null }');
  service = await start();
  assert.ok(service.config.config.privacy.damaged);
  assert.ok(service.config.config.privacy.keywords.includes("zebra-secret"));
});

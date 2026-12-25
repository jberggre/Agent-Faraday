// A settings file that cannot be read is kept, said out loud, and nothing is treated as public until the owner fixes it.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { FaradayService } from "../packages/kernel/src/index.ts";
import { tempDir } from "./helpers.ts";

async function setup(t: test.TestContext) {
  const tmp = tempDir();
  const open: FaradayService[] = [];
  t.after(() => {
    for (const service of open) service.close();
    tmp.cleanup();
  });
  const start = async () => {
    const service = new FaradayService({ dataDir: join(tmp.dir, "data"), seedSample: false, startScheduler: false });
    await service.init();
    open.push(service);
    return service;
  };
  const stop = () => open.pop()!.close();
  const config = join(tmp.dir, "data", "config");
  const aside = (name: string) => readdirSync(config).filter((entry) => entry.startsWith(`${name}.damaged-`));
  return { dir: tmp.dir, start, stop, config, aside };
}

test("a damaged faraday.json is kept, warned about, and everything stays private until the owner saves privacy settings", async (t) => {
  const { dir, start, stop, config, aside } = await setup(t);
  let service = await start();
  const workspace = service.sessions.addWorkspace({ path: dir, name: "w" });
  service.updatePrivacy({ privateProjects: ["calc-demo"], keywords: ["zebra-secret"] });
  stop();
  const broken = '{ "identity": {';
  writeFileSync(join(config, "faraday.json"), broken);

  service = await start();
  const [kept] = aside("faraday.json");
  assert.equal(readFileSync(join(config, kept), "utf8"), broken);
  const privacy = () => service.config.config.privacy;
  assert.ok(privacy().notice?.includes(kept));
  assert.equal(privacy().checks, true);
  assert.deepEqual(privacy().privateProjects, ["calc-demo"], "read back from automations.json");
  assert.ok(privacy().keywords.includes("zebra-secret"));
  assert.equal(service.config.config.reach.read, "project");
  assert.equal(service.store.getWorkspace(workspace.id)?.private, true);
  assert.equal(service.store.listWorkspaces()[0].private, true);
  assert.ok(service.store.listAudit(50).some((entry) => entry.kind === "config.damaged"));

  // Other saves and another start do not lift it.
  service.updateHarness({ maxSteps: 12 });
  stop();
  service = await start();
  assert.equal(service.store.getWorkspace(workspace.id)?.private, true);
  assert.equal(readFileSync(join(config, kept), "utf8"), broken);

  service.updatePrivacy({ checks: true });
  assert.equal(privacy().notice, undefined);
  assert.equal(service.store.getWorkspace(workspace.id)?.private, false);
});

test("privacy settings of the wrong kind count as damage", async (t) => {
  const { start, stop, config, aside } = await setup(t);
  await start();
  stop();
  writeFileSync(join(config, "faraday.json"), JSON.stringify({ privacy: { privateProjects: "calc-demo" } }));
  const service = await start();
  assert.equal(aside("faraday.json").length, 1);
  assert.ok(service.config.config.privacy.notice);
});

test("a damaged models.json or agents.json is kept, not written over", async (t) => {
  const { start, stop, config, aside } = await setup(t);
  await start();
  stop();
  writeFileSync(join(config, "models.json"), "{ models");
  writeFileSync(join(config, "agents.json"), "[ agents");
  let service = await start();
  assert.equal(readFileSync(join(config, "models.json"), "utf8"), "{ models");
  service.updateHarness({ maxSteps: 11 });
  assert.equal(readFileSync(join(config, aside("models.json")[0]), "utf8"), "{ models");
  assert.equal(readFileSync(join(config, aside("agents.json")[0]), "utf8"), "[ agents");
  // Damaged while Faraday runs: the next save keeps it too.
  writeFileSync(join(config, "faraday.json"), "{ half");
  service.updateHarness({ maxSteps: 12 });
  assert.equal(readFileSync(join(config, aside("faraday.json")[0]), "utf8"), "{ half");
  stop();
  service = await start();
  assert.equal(service.config.config.harness.maxSteps, 12);
});

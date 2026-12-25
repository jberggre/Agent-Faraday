// What an online subagent reads gets the same privacy check as what the main run reads.
import test from "node:test";
import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import type { FaradayService } from "../packages/kernel/src/index.ts";
import { makeService, tempDir } from "./helpers.ts";
import { leakServer, turn } from "./helpers/leakRig.ts";

const MARK = "zebra-acquisition-2207";
const KEY = `sk-${"q".repeat(40)}`;

async function run(checks: boolean, text: string, prepare: (service: FaradayService) => void = () => {}) {
  const online = await leakServer("unused");
  const made = await makeService();
  const project = tempDir("faraday-subagent-fence-");
  writeFileSync(join(project.dir, "notes.txt"), text);
  process.env.FAKE_ONLINE_KEY = "made-up-key-000000";
  made.service.config.updatePrivacy({ checks });
  prepare(made.service);
  made.service.config.updateModels({
    ollamaUrl: "http://127.0.0.1:1",
    providers: [{ id: "online", label: "Online", kind: "openai", baseUrl: `http://127.0.0.1:${online.port}/v1`, model: "big-online", apiKeyEnv: "FAKE_ONLINE_KEY", private: false }],
  });
  const workspace = made.service.sessions.addWorkspace({ path: project.dir });
  const session = made.service.sessions.createSession(workspace.id);
  online.calls.push({ name: "subagent", arguments: { prompt: "read notes.txt and report" } }, { name: "fs_read", arguments: { path: "notes.txt" } });
  try {
    await turn(made.service, session.id, "look around", { mode: "build" });
    return online.sent;
  } finally {
    made.cleanup();
    project.cleanup();
    online.close();
  }
}

test("a private keyword in a file the subagent reads is not sent online", async () => {
  const sent = await run(true, `confidential: ${MARK}\n`);
  assert.ok(sent.length >= 2, "the subagent ran");
  assert.equal(sent.some((body) => body.includes(MARK)), false, "the file left this computer");
});

test("with privacy checks off a key the subagent reads is replaced before it is sent", async () => {
  const sent = await run(false, `deploy with ${KEY}\n`);
  assert.ok(sent.length >= 3, "the subagent read the file and answered");
  assert.equal(sent.some((body) => body.includes(KEY)), false, "the key left this computer");
});

test("a remembered fact with a private keyword is not given to an online subagent", async () => {
  const sent = await run(true, "nothing here\n", (service) => {
    service.updatePrivacy({ checks: false });
    service.memory.addFact({ text: `Project confidential code is ${MARK}`, scope: "project" });
    service.store.db.prepare("UPDATE facts SET privacy = 'public'").run();
    service.updatePrivacy({ checks: true });
  });
  assert.ok(sent.length >= 2, "the subagent ran");
  assert.equal(sent.some((body) => body.includes(MARK)), false, "the fact left this computer");
});

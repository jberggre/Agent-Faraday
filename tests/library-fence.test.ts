// Library documents go along with a request. One that matches a private keyword stays off online models.
import test from "node:test";
import assert from "node:assert/strict";
import { makeService, tempDir } from "./helpers.ts";
import { leakServer, turn } from "./helpers/leakRig.ts";

const MARK = "zebra-settlement-6183";

test("a Library document with a private keyword is not sent to an online model", async () => {
  const online = await leakServer("unused");
  const made = await makeService();
  const project = tempDir("faraday-library-fence-");
  process.env.FAKE_ONLINE_KEY = "made-up-key-000000";
  made.service.config.updateModels({
    ollamaUrl: "http://127.0.0.1:1",
    providers: [{ id: "online", label: "Online", kind: "openai", baseUrl: `http://127.0.0.1:${online.port}/v1`, model: "big-online", apiKeyEnv: "FAKE_ONLINE_KEY", private: false }],
  });
  try {
    made.service.memory.addKnowledge({ title: "Harbor settlement terms", body: `Confidential. The harbor settlement figure is ${MARK}.` });
    made.service.memory.addKnowledge({ title: "Harbor opening hours", body: "The harbor opens at nine." });
    const workspace = made.service.sessions.addWorkspace({ path: project.dir });
    await turn(made.service, made.service.sessions.createSession(workspace.id).id, "what about the harbor settlement terms and opening hours?");
    assert.equal(online.sent.length, 1);
    assert.equal(online.sent[0].includes(MARK), false, "the document left this computer");
    assert.match(online.sent[0], /opens at nine/);
  } finally {
    made.cleanup();
    project.cleanup();
    online.close();
  }
});

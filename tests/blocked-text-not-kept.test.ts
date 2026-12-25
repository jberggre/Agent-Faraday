// The record of a blocked request says why. It does not keep the words, which would outlive a deleted chat.
import test from "node:test";
import assert from "node:assert/strict";
import { makeService, tempDir } from "./helpers.ts";
import { leakServer, turn } from "./helpers/leakRig.ts";
import { deletePrivateChat } from "../apps/daemon/src/chatDelete.ts";

const MARK = "zebra-layoffs-3308";

test("nothing of a blocked request is left once its chat is deleted", async () => {
  const local = await leakServer();
  const online = await leakServer("unused");
  const made = await makeService();
  const project = tempDir("faraday-receipt-");
  process.env.FAKE_ONLINE_KEY = "made-up-key-000000";
  made.service.config.updateModels({
    ollamaUrl: `http://127.0.0.1:${local.port}`,
    providers: [{ id: "online", label: "Online", kind: "openai", baseUrl: `http://127.0.0.1:${online.port}/v1`, model: "big-online", apiKeyEnv: "FAKE_ONLINE_KEY", private: false }],
  });
  try {
    const workspace = made.service.sessions.addWorkspace({ path: project.dir });
    const id = made.service.sessions.createSession(workspace.id).id;
    await turn(made.service, id, `confidential ${MARK}`, { route: "deep" });
    assert.equal(made.service.store.listFenceReceipts().length, 1);
    await turn(made.service, id, "keep it here then", { route: "private" });
    assert.equal(deletePrivateChat(made.service, id, false), null);
    const rows = JSON.stringify(made.service.store.listFenceReceipts());
    assert.equal(rows.includes(MARK), false, rows);
  } finally {
    made.cleanup();
    project.cleanup();
    local.close();
    online.close();
  }
});

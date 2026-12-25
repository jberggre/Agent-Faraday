// The planner and local plan steps promise the model on this computer, so they must not use one that runs elsewhere.
import test from "node:test";
import assert from "node:assert/strict";
import { makeService, tempDir } from "./helpers.ts";
import { elsewhere, leakServer } from "./helpers/leakRig.ts";
import { realPlannerModel } from "../apps/daemon/src/planWiring.ts";

test("the planner sends nothing to an Ollama on another machine", async () => {
  const server = await leakServer();
  const made = await makeService();
  const project = tempDir("faraday-planner-local-");
  try {
    made.service.config.updateModels({ ollamaUrl: elsewhere(server.port), providers: [] });
    const workspace = made.service.sessions.addWorkspace({ path: project.dir, private: true });
    const session = made.service.sessions.createSession(workspace.id);
    await assert.rejects(realPlannerModel(made.service, session.id)("plan zebra-audit-1190"), /does not run on this computer/);
    assert.equal(server.sent.length, 0);
  } finally {
    made.cleanup();
    project.cleanup();
    server.close();
  }
});

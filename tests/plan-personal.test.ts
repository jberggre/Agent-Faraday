// A plan is judged private when it is made. A chat can see the owner's files after that (a local step reads them, or a
// file is attached), and what it saw is passed on to later steps. Those must not go outside.

import test from "node:test";
import assert from "node:assert/strict";
import { FaradayService } from "../packages/kernel/src/service.ts";
import { realRunners } from "../apps/daemon/src/planWiring.ts";
import { tempDir } from "./helpers.ts";

test("once a chat has seen the owner's files, no plan step goes to a helper or an online model", async (t) => {
  const tmp = tempDir();
  const service = new FaradayService({ dataDir: tmp.dir, seedSample: false, startScheduler: false });
  await service.init();
  t.after(() => {
    service.close();
    tmp.cleanup();
  });
  const provider = service.config.config.models.providers[0];
  const workspace = service.sessions.addWorkspace({ path: tmp.dir, name: "Work" });
  const session = service.sessions.createSession(workspace.id);
  service.emitEvent(session.id, undefined, "note", { kind: "personal", text: "Faraday looked at your own files." });
  const ctx = { plan: { private: false, task: "x" }, step: { id: "s", kind: "review", provider: provider.id }, sessionId: session.id, runId: "run_x", prompt: "what an earlier step read" };
  const runners = realRunners(service);
  const hosted = await runners.hosted!(provider.id, ctx as never);
  assert.equal(hosted?.ok, false);
  assert.match(String(hosted && "detail" in hosted ? hosted.detail : ""), /your own files/);
  await assert.rejects(runners.helper("antigravity", "review", ctx as never), /your own files/);
});

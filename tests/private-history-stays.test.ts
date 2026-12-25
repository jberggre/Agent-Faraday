// What was said on the "This computer only" route stays on this computer, also after the route is changed
// or the work is carried into another chat.
import test from "node:test";
import assert from "node:assert/strict";
import { makeService, tempDir } from "./helpers.ts";
import { leakServer, turn } from "./helpers/leakRig.ts";

const MARK = "zebra-diagnosis-4402";

async function rig() {
  const local = await leakServer();
  const online = await leakServer("unused");
  const made = await makeService();
  const project = tempDir("faraday-private-history-");
  process.env.FAKE_ONLINE_KEY = "made-up-key-000000";
  made.service.config.updateModels({
    ollamaUrl: `http://127.0.0.1:${local.port}`,
    providers: [{ id: "online", label: "Online", kind: "openai", baseUrl: `http://127.0.0.1:${online.port}/v1`, model: "big-online", apiKeyEnv: "FAKE_ONLINE_KEY", private: false }],
  });
  const workspace = made.service.sessions.addWorkspace({ path: project.dir });
  const chat = () => made.service.sessions.createSession(workspace.id).id;
  /** Ollama stops answering, so Auto and Deep would reach for the online model. */
  const localGone = () => {
    local.close();
    made.service.gateway.invalidateLocalProbe();
  };
  return { local, online, service: made.service, chat, localGone, cleanup: () => { made.cleanup(); project.cleanup(); local.close(); online.close(); } };
}

const left = (sent: string[]) => sent.some((body) => body.includes(MARK));

for (const route of ["deep", "auto"]) {
  test(`a This computer only message is not sent online after switching the chat to ${route}`, async () => {
    const r = await rig();
    try {
      const id = r.chat();
      assert.equal((await turn(r.service, id, `my ${MARK} results`, { route: "private" })).status, "done");
      if (route === "auto") r.localGone();
      await turn(r.service, id, "and what next?", { route });
      assert.equal(left(r.online.sent), false, "the earlier private message was sent online");
    } finally {
      r.cleanup();
    }
  });
}

test("a chat that carries on from a This computer only chat stays on this computer too", async () => {
  const r = await rig();
  try {
    const first = r.chat();
    // A private attempt that was cut off after changing something.
    const run = await turn(r.service, first, "sync the notes", { route: "private" });
    assert.equal(run.status, "done", run.error);
    const runId = r.service.store.listSessionRuns(first)[0].id;
    r.service.store.db.prepare("UPDATE runs SET status = 'failed' WHERE id = ?").run(runId);
    r.service.emitEvent(first, runId, "tool.started", { toolCallId: "t1", name: "run_command", arguments: { command: `echo ${MARK}` } });
    r.service.emitEvent(first, runId, "tool.finished", { toolCallId: "t1", name: "run_command", ok: true, output: MARK });

    const second = r.chat();
    // The local model repeats what it was told about the earlier attempt.
    r.local.replies.push(`Earlier you ran echo ${MARK}.`);
    await turn(r.service, second, "sync the notes");
    r.localGone();
    await turn(r.service, second, "go on", { route: "deep" });
    assert.equal(left(r.online.sent), false, "what the private chat got back was sent online");
  } finally {
    r.cleanup();
  }
});

test("an outside helper is not handed a This computer only chat", async () => {
  const r = await rig();
  try {
    const id = r.chat();
    await turn(r.service, id, `my ${MARK} results`, { route: "private" });
    const workspaceId = r.service.sessions.getSession(id)!.workspaceId;
    await assert.rejects(r.service.subagents.delegateDirect({ workspaceId, helperId: "claude", prompt: "review", sessionId: id }), /This computer only/);
  } finally {
    r.cleanup();
  }
});

test("an ordinary chat still goes to the online model", async () => {
  const r = await rig();
  try {
    await turn(r.service, r.chat(), "hello", { route: "deep" });
    assert.equal(r.online.sent.length, 1);
  } finally {
    r.cleanup();
  }
});

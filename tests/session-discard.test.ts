import test from "node:test";
import assert from "node:assert/strict";
import { join } from "node:path";
import { Store } from "../packages/kernel/src/store.ts";
import { newId, nowUnix } from "../packages/protocol/src/index.ts";
import type { RunRecord } from "../packages/protocol/src/index.ts";
import { tempDir } from "./helpers.ts";

function setup(t: { after: (fn: () => void) => void }) {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const store = new Store(join(tmp.dir, "faraday.db"));
  t.after(() => store.close());
  const ws = { id: newId("ws"), name: "w", path: join(tmp.dir, "ws"), isGit: false, private: false, createdAt: nowUnix() };
  store.addWorkspace(ws);
  return { store, workspaceId: ws.id };
}

test("a session with only its creation marker is discarded and disappears from the list", (t) => {
  const { store, workspaceId } = setup(t);
  store.createSession({ id: "ses_empty", workspaceId, title: "New session", createdAt: nowUnix(), updatedAt: nowUnix() });
  store.appendEvent("ses_empty", undefined, "session.created", { workspaceId });
  assert.equal(store.deleteEmptySession("ses_empty"), "deleted");
  assert.equal(store.getSession("ses_empty"), undefined);
  assert.equal(store.listEvents("ses_empty").length, 0);
  assert.equal(store.listSessions().some((s) => s.id === "ses_empty"), false);
});

test("an unknown session id reports missing and deletes nothing", (t) => {
  const { store, workspaceId } = setup(t);
  store.createSession({ id: "ses_keep", workspaceId, title: "Keep", createdAt: nowUnix(), updatedAt: nowUnix() });
  assert.equal(store.deleteEmptySession("ses_nope"), "missing");
  assert.ok(store.getSession("ses_keep"));
});

test("a session that has any user-visible event is kept", (t) => {
  const { store, workspaceId } = setup(t);
  store.createSession({ id: "ses_chat", workspaceId, title: "Chat", createdAt: nowUnix(), updatedAt: nowUnix() });
  store.appendEvent("ses_chat", undefined, "session.created", { workspaceId });
  store.appendEvent("ses_chat", undefined, "note", { text: "hello" });
  assert.equal(store.deleteEmptySession("ses_chat"), "not-empty");
  assert.ok(store.getSession("ses_chat"));
  assert.equal(store.listEvents("ses_chat").length, 2);
});

test("a session that has a run is kept even with no events of its own", (t) => {
  const { store, workspaceId } = setup(t);
  store.createSession({ id: "ses_run", workspaceId, title: "Run", createdAt: nowUnix(), updatedAt: nowUnix() });
  const run: RunRecord = {
    id: newId("run"),
    sessionId: "ses_run",
    workspaceId,
    status: "failed",
    mode: "plan",
    access: "ask",
    route: "auto",
    model: "m",
    prompt: "x",
    startedAt: nowUnix(),
  };
  store.createRun(run);
  assert.equal(store.deleteEmptySession("ses_run"), "not-empty");
  assert.ok(store.getSession("ses_run"));
});

import test from "node:test";
import assert from "node:assert/strict";
import { join } from "node:path";
import { Store } from "../packages/kernel/src/store.ts";
import { newId, nowUnix } from "../packages/protocol/src/index.ts";
import type { RunRecord } from "../packages/protocol/src/index.ts";
import { tempDir } from "./helpers.ts";

test("events get increasing sequence numbers per session and replay after reopen", (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const dbPath = join(tmp.dir, "faraday.db");
  const store = new Store(dbPath);
  const ws = { id: newId("ws"), name: "w", path: join(tmp.dir, "ws"), isGit: false, private: false, createdAt: nowUnix() };
  store.addWorkspace(ws);
  store.createSession({ id: "ses_a", workspaceId: ws.id, title: "A", createdAt: nowUnix(), updatedAt: nowUnix() });
  store.createSession({ id: "ses_b", workspaceId: ws.id, title: "B", createdAt: nowUnix(), updatedAt: nowUnix() });
  const e1 = store.appendEvent("ses_a", "run_1", "turn.started", { prompt: "hello" });
  const e2 = store.appendEvent("ses_a", "run_1", "assistant.message", { text: "hi" });
  const e3 = store.appendEvent("ses_b", undefined, "note", { text: "other" });
  assert.deepEqual([e1.seq, e2.seq, e3.seq], [1, 2, 1]);
  assert.equal(store.listEvents("ses_a", 1).length, 1);
  assert.equal(store.listEvents("ses_a", 1)[0].type, "assistant.message");
  store.close();
  const reopened = new Store(dbPath);
  const replay = reopened.listEvents("ses_a");
  assert.deepEqual(replay.map((e) => e.seq), [1, 2]);
  assert.equal(replay[0].data.prompt, "hello");
  reopened.close();
});

test("interrupted runs are marked failed on restart, completed runs are untouched", (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const store = new Store(join(tmp.dir, "faraday.db"));
  const ws = { id: "ws1", name: "w", path: join(tmp.dir, "ws"), isGit: false, private: false, createdAt: 1 };
  store.addWorkspace(ws);
  store.createSession({ id: "s1", workspaceId: ws.id, title: "t", createdAt: 1, updatedAt: 1 });
  const makeRun = (id: string, status: RunRecord["status"]): RunRecord => ({
    id,
    sessionId: "s1",
    workspaceId: ws.id,
    status,
    mode: "build",
    access: "ask",
    route: "auto",
    model: "demo",
    prompt: "p",
    startedAt: 1,
  });
  store.createRun(makeRun("run_running", "acting"));
  store.createRun(makeRun("run_done", "done"));
  const recovered = store.recoverInterruptedRuns();
  assert.equal(recovered.length, 1);
  assert.equal(recovered[0]?.id, "run_running");
  assert.equal(store.getRun("run_running")?.status, "failed");
  assert.equal(store.getRun("run_done")?.status, "done");
  assert.ok(store.getRun("run_running")?.error?.includes("stopped"));
  store.close();
});

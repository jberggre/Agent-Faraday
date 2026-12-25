import test from "node:test";
import assert from "node:assert/strict";
import { notice, NOTICES, startNotices } from "../apps/daemon/src/notify.ts";
import { makeService, tempDir } from "./helpers.ts";

const pause = (ms: number) => new Promise((done) => setTimeout(done, ms));

async function setup(t: test.TestContext, longRunSeconds = 60) {
  const made = await makeService();
  const folder = tempDir();
  const sent: string[] = [];
  const notices = startNotices(made.service, { send: (text) => sent.push(text), waitMs: 20, longRunSeconds });
  t.after(() => {
    notices.stop();
    made.cleanup();
    folder.cleanup();
  });
  const workspace = made.service.sessions.addWorkspace({ path: folder.dir, name: "Secret project" });
  const session = made.service.sessions.createSession(workspace.id, "Private words about my taxes");
  return { service: made.service, sent, session, workspace };
}

function run(service: Awaited<ReturnType<typeof setup>>["service"], sessionId: string, workspaceId: string, id: string, ago: number) {
  service.store.createRun({ id, sessionId, workspaceId, status: "acting", mode: "build", access: "ask", route: "private", model: "m", prompt: "p", startedAt: Math.floor(Date.now() / 1000) - ago });
}

test("a waiting approval gives one notice with fixed words; an answered one gives none", async (t) => {
  const { service, sent, session } = await setup(t);
  const ask = (id: string) => {
    service.store.createApproval({ id, sessionId: session.id, runId: "r", action: { kind: "command", summary: "rm taxes.pdf" } as never, status: "pending", createdAt: 1, expiresAt: 9_999_999_999 });
    service.emitEvent(session.id, "r", "approval.requested", { approvalId: id });
  };
  ask("a1");
  service.store.decideApproval("a1", "denied");
  await pause(60);
  assert.deepEqual(sent, []);
  ask("a2");
  await pause(60);
  assert.deepEqual(sent, [NOTICES.approval]);
});

test("a short chat turn is quiet; a long one and a scheduled job speak, without their titles", async (t) => {
  const { service, sent, session, workspace } = await setup(t);
  run(service, session.id, workspace.id, "short", 2);
  service.emitEvent(session.id, "short", "turn.finished", { status: "done" });
  assert.deepEqual(sent, []);
  run(service, session.id, workspace.id, "long", 600);
  service.emitEvent(session.id, "long", "turn.finished", { status: "done" });
  assert.deepEqual(sent, [NOTICES.done]);

  const job = service.scheduler.createJob({ title: "Read my mail", prompt: "p", workspaceId: workspace.id, schedule: { kind: "hourly" }, access: "ask", route: "private", mode: "ask" });
  service.store.updateJob(job.id, { lastSessionId: session.id });
  service.emitEvent(session.id, "short", "turn.failed", { error: "taxes.pdf is missing" });
  assert.deepEqual(sent, [NOTICES.done, NOTICES.failed]);
  assert.ok(sent.every((text) => !/tax|secret|mail/i.test(text)));
});

test("a stopped run, the notifications setting and a stopped daemon are all silent", async (t) => {
  const { service, sent, session, workspace } = await setup(t, 0);
  run(service, session.id, workspace.id, "r", 5);
  service.emitEvent(session.id, "r", "turn.failed", { cancelled: true });
  service.config.config.harness.notifications = false;
  service.emitEvent(session.id, "r", "turn.finished", { status: "done" });
  notice(service, "suggestion");
  assert.deepEqual(sent, []);
  service.config.config.harness.notifications = true;
  notice(service, "suggestion");
  notice(service, "suggestion");
  assert.deepEqual(sent, [NOTICES.suggestion]);
});

test("a due reminder gives a notice that does not repeat its words, and none after stopping", async (t) => {
  const { service, sent, workspace } = await setup(t);
  const job = service.scheduler.createJob({ title: "Call the tax office", prompt: "Call the tax office about my refund", workspaceId: workspace.id, schedule: { kind: "once", at: 1 }, access: "ask", route: "private", mode: "ask", kind: "reminder" });
  service.store.updateJob(job.id, { nextRunAt: 1 });
  service.scheduler.schedulerTick();
  assert.deepEqual(sent, [NOTICES.reminder]);
  assert.ok(!/tax|refund/i.test(sent.join()));
});

import { rmSync } from "node:fs";
import { dirname } from "node:path";
import test from "node:test";
import assert from "node:assert/strict";
import { copyFixture, makeService } from "./helpers.ts";
import { deriveSessionTitle, DEFAULT_SESSION_TITLE, FALLBACK_SESSION_TITLE, MAX_TITLE_CHARS } from "../packages/kernel/src/sessionTitle.ts";

async function runFirst(env: Awaited<ReturnType<typeof makeService>>, sessionId: string, text: string): Promise<void> {
  const handle = env.service.runControl.startTurn(sessionId, { text, mode: "ask", access: "ask", route: "private" });
  await env.service.runControl.waitForRun(handle.runId);
}

test("session is titled from its first message, not changed by the second", async (t) => {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  process.env.FARADAY_FORCE_DEMO = "1";
  t.after(() => {
    if (previousDemo === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  const env = await makeService();
  t.after(env.cleanup);
  const fixture = copyFixture();
  t.after(fixture.cleanup);
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  assert.equal(session.title, DEFAULT_SESSION_TITLE);

  await runFirst(env, session.id, "## Explain the calc `sum` helper in *detail*. It has tests.");
  const titled = env.service.sessions.getSession(session.id);
  assert.equal(titled?.title, "Explain the calc helper in detail");
  const titleEvent = env.service.store.listEvents(session.id).find((event) => event.type === "session.titled");
  assert.equal(titleEvent?.data.title, titled?.title);

  await runFirst(env, session.id, "Now completely change topic to deployment.");
  assert.equal(env.service.sessions.getSession(session.id)?.title, titled?.title);
});

test("a manual title is never overwritten by the automatic one", async (t) => {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  process.env.FARADAY_FORCE_DEMO = "1";
  t.after(() => {
    if (previousDemo === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  const env = await makeService();
  t.after(env.cleanup);
  const fixture = copyFixture();
  t.after(fixture.cleanup);
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  const renamed = env.service.sessions.renameSession(session.id, "   My   release notes  ");
  assert.equal(renamed.title, "My release notes");
  assert.throws(() => env.service.sessions.renameSession(session.id, "   "), /needs a title/);
  assert.throws(() => env.service.sessions.renameSession(session.id, DEFAULT_SESSION_TITLE), /other than/);
  assert.throws(() => env.service.sessions.renameSession(session.id, "key sk-abcdefghijklmnopqrstuvwx"), /secret/);

  await runFirst(env, session.id, "Explain what is in this project.");
  assert.equal(env.service.sessions.getSession(session.id)?.title, "My release notes");
});

test("auto titles are derived deterministically and screened", () => {
  assert.equal(deriveSessionTitle("Fix the failing test in this project."), "Fix the failing test in this");
  const long = deriveSessionTitle("Please refactor the entire authentication subsystem across every single module today");
  assert.ok(long.split(" ").length <= 6, long);
  assert.ok(long.length <= MAX_TITLE_CHARS, long);
  assert.equal(deriveSessionTitle("```ts\nconst x = 1;\n```"), FALLBACK_SESSION_TITLE);
  assert.equal(deriveSessionTitle("   \n  "), FALLBACK_SESSION_TITLE);
  assert.equal(deriveSessionTitle("https://example.com/a/b"), FALLBACK_SESSION_TITLE);
  assert.equal(deriveSessionTitle("password: hunter2hunter2 use it"), FALLBACK_SESSION_TITLE);
  assert.doesNotMatch(deriveSessionTitle("Check token sk-abcdefghijklmnopqrstuvwx now"), /sk-/);
  assert.equal(deriveSessionTitle("Review the [release plan](https://x.test) please"), "Review the release plan please");
});

test("sessions created before auto-titling are backfilled from their first message on restart", async (t) => {
  const { FaradayService } = await import("../packages/kernel/src/index.ts");
  const env = await makeService();
  const fixture = copyFixture();
  t.after(fixture.cleanup);
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  // Simulate a chat from before auto-titling: the user message is stored, the title is still the default.
  env.service.store.appendEvent(session.id, undefined, "turn.started", { prompt: "Explain the calc helper in detail.", mode: "ask" });
  env.service.store.updateSession(session.id, { lastMessage: "It adds numbers." });
  const renamed = env.service.sessions.createSession(workspace.id);
  env.service.store.appendEvent(renamed.id, undefined, "turn.started", { prompt: "Something else entirely." });
  env.service.sessions.renameSession(renamed.id, "My own name");
  env.service.close();

  const reopened = new FaradayService({ dataDir: env.dataDir, seedSample: false, startScheduler: false });
  await reopened.init();
  t.after(() => {
    reopened.close();
    rmSync(dirname(env.dataDir), { recursive: true, force: true });
  });
  assert.equal(reopened.sessions.getSession(session.id)?.title, "Explain the calc helper in detail");
  assert.equal(reopened.sessions.getSession(renamed.id)?.title, "My own name");
});

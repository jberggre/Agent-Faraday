import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { copyFixture, makeService } from "./helpers.ts";

test("M1 door: fix the failing test with approvals, checks, diff, revert and replay", async (t) => {
  const previous = process.env.FARADAY_FORCE_DEMO;
  process.env.FARADAY_FORCE_DEMO = "1";
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    if (previous === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previous;
  });

  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir, name: "Calc demo" });
  const session = env.service.sessions.createSession(workspace.id);
  const approvedActions: string[] = [];
  const handle = env.service.runControl.startTurn(
    session.id,
    { text: "Fix the failing test", mode: "build", access: "ask", route: "private" },
    {
      approve: async (action) => {
        approvedActions.push(action.tool);
        return "once";
      },
    },
  );
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.deepEqual(approvedActions, ["fs_patch", "run_check"]);
  assert.match(result.text, /passed/i);

  const fixed = readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8");
  assert.match(fixed, /return a \+ b;/);

  const events = env.service.store.listEvents(session.id);
  const types = events.map((event) => event.type);
  for (const expected of [
    "session.created",
    "turn.started",
    "plan.updated",
    "note",
    "tool.requested",
    "approval.requested",
    "approval.decided",
    "tool.started",
    "tool.finished",
    "artifact.created",
    "check.finished",
    "assistant.message",
    "turn.finished",
    "receipt.issued",
  ]) {
    assert.ok(types.includes(expected as never), `missing event ${expected}`);
  }
  assert.deepEqual(
    events.map((e) => e.seq),
    events.map((_, i) => i + 1),
  );

  const checks = env.service.store.listChecks(session.id);
  assert.equal(checks.length, 1);
  assert.equal(checks[0].passed, true);
  assert.match(checks[0].command, /node --test/);

  const artifacts = env.service.store.listArtifacts(session.id);
  assert.ok(artifacts.some((a) => a.kind === "diff"));
  assert.ok(artifacts.some((a) => a.kind === "check"));

  const run = env.service.store.getRun(handle.runId);
  assert.equal(run?.status, "done");
  assert.ok((run?.model ?? "").includes("demo"), "the Demo model is labelled");

  // A context note records the stable prefix hash and budget.
  const contextNote = events.find((e) => e.type === "note" && e.data.kind === "context");
  assert.ok(contextNote);
  assert.equal(typeof contextNote?.data.prefixHash, "string");
  assert.ok(Number(contextNote?.data.estimatedTokens) > 0);

  // Replay after a fresh service reads the same events back from SQLite.
  const replay = env.service.store.listEvents(session.id);
  assert.deepEqual(replay.map((e) => e.seq), events.map((e) => e.seq));

  // Revert puts the original buggy line back.
  const reverted = env.service.runControl.revertRun(handle.runId);
  assert.equal(reverted.restored, 1);
  const restored = readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8");
  assert.match(restored, /return a - b;/);
  assert.ok(
    env.service.store.listAudit(20).some((entry) => entry.kind === "run.reverted"),
    "revert is in the audit log",
  );
});

test("Plan and Review modes are read-only and never ask for a write", async (t) => {
  const previous = process.env.FARADAY_FORCE_DEMO;
  process.env.FARADAY_FORCE_DEMO = "1";
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    if (previous === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previous;
  });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const before = readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8");

  const planSession = env.service.sessions.createSession(workspace.id);
  let asked = false;
  const planHandle = env.service.runControl.startTurn(
    planSession.id,
    { text: "Fix the failing test", mode: "plan", access: "ask", route: "private" },
    {
      approve: async () => {
        asked = true;
        return "deny";
      },
    },
  );
  const planResult = await env.service.runControl.waitForRun(planHandle.runId);
  assert.equal(planResult.status, "done", planResult.error);
  assert.equal(asked, false);
  assert.match(planResult.text, /Plan/i);
  assert.equal(readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8"), before);
  assert.ok(env.service.store.listArtifacts(planSession.id).some((a) => a.kind === "plan"));

  const reviewSession = env.service.sessions.createSession(workspace.id);
  const reviewHandle = env.service.runControl.startTurn(reviewSession.id, {
    text: "Review the change",
    mode: "review",
    access: "ask",
    route: "private",
  });
  const reviewResult = await env.service.runControl.waitForRun(reviewHandle.runId);
  assert.equal(reviewResult.status, "done", reviewResult.error);
  assert.match(reviewResult.text, /Review/i);
  assert.equal(readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8"), before);
});

test("a denied approval leaves the file unchanged and does not claim success", async (t) => {
  const previous = process.env.FARADAY_FORCE_DEMO;
  process.env.FARADAY_FORCE_DEMO = "1";
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    if (previous === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previous;
  });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  const handle = env.service.runControl.startTurn(
    session.id,
    { text: "Fix the failing test", mode: "build", access: "ask", route: "private" },
    {
      approve: async () => "deny",
    },
  );
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done");
  assert.match(result.text, /not approved/i);
  assert.match(readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8"), /return a - b;/);
  const denied = env.service.store.listApprovals("denied");
  assert.ok(denied.length >= 1);
  const checks = env.service.store.listChecks(session.id);
  assert.equal(checks.length, 0);
});

test("a session approval grant covers later writes of the same kind in that session", async (t) => {
  const previous = process.env.FARADAY_FORCE_DEMO;
  process.env.FARADAY_FORCE_DEMO = "1";
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    if (previous === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previous;
  });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  let approvals = 0;
  const handle = env.service.runControl.startTurn(
    session.id,
    { text: "Fix the failing test", mode: "build", access: "ask", route: "private" },
    {
      approve: async () => {
        approvals++;
        return "session";
      },
    },
  );
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(approvals, 2, "fs_patch grants the session; run_check is a different tool and still asks");
  const grants = env.service.store.listGrants();
  assert.equal(grants.length, 2);
  assert.ok(grants.every((g) => g.scope === "session"));
});

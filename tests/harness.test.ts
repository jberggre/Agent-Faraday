import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { FULL_ACCESS_PHRASE } from "@faraday/protocol";
import { RunnerManager } from "../packages/kernel/src/runners.ts";
import { copyFixture, makeService, tempDir } from "./helpers.ts";

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitFor<T>(fn: () => T | undefined, timeoutMs = 20_000): Promise<T> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const value = fn();
    if (value) return value;
    if (Date.now() > deadline) throw new Error("Timed out waiting for condition.");
    await sleep(100);
  }
}

function installFakeHelper(binDir: string, name: string, script: string): void {
  mkdirSync(binDir, { recursive: true });
  const path = join(binDir, name);
  writeFileSync(path, script, "utf8");
  chmodSync(path, 0o755);
}

function withPath<T>(binDir: string, fn: () => Promise<T>): Promise<T> {
  const previous = process.env.PATH ?? "";
  process.env.PATH = `${binDir}:/usr/bin:/bin`;
  return fn().finally(() => {
    process.env.PATH = previous;
  });
}

const FAKE_CLAUDE = `#!/bin/sh
if [ "$1" = "--version" ]; then echo "fake-claude 1.0.0"; exit 0; fi
prompt=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ]; then prompt="$arg"; fi
  prev="$arg"
done
case "$prompt" in
  *proof.txt*) echo "READY"; exit 0 ;;
  *FAIL_LANE*) echo "fake helper failed"; exit 1 ;;
esac
case " $* " in
  *" --permission-mode acceptEdits "*)
    sleep 0.4
    printf 'built by fake helper\\n' > helper.txt
    sed -i 's/return a - b;/return a + b;/' src/calc.mjs
    echo "Built helper.txt and fixed src/calc.mjs."
    printf 'tokens: 1234\\ncost: $0.05\\n'
    exit 0 ;;
esac
echo "Review report: no defects found."
exit 0
`;

test("missions and loops run bounded turns, respect STOP, steering and budgets", async (t) => {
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

  const mission = env.service.registry.createRunner({
    kind: "mission",
    title: "Explain the project",
    objective: "Explain what is in this project.",
    workspaceId: workspace.id,
    mode: "ask",
    access: "auto",
    route: "private",
    maxTurns: 1,
    maxMinutes: 5,
    checkinSeconds: 60,
  });
  assert.equal(mission.status, "idle");
  env.service.registry.steerRunner(mission.id, "Keep the answer short.");
  assert.ok(env.service.registry.getRunner(mission.id)?.progress.some((line) => line.includes("Keep the answer short")));

  env.service.setAutonomyStopped(true);
  assert.throws(() => env.service.registry.startRunner(mission.id), /STOP/);
  env.service.setAutonomyStopped(false);

  env.service.registry.startRunner(mission.id);
  const finished = await waitFor(() => {
    const current = env.service.registry.getRunner(mission.id);
    return current && current.status !== "running" ? current : undefined;
  });
  assert.equal(finished.status, "done", finished.lastError);
  assert.equal(finished.turns, 1);
  assert.ok(finished.sessionId);
  assert.ok(finished.stopReason);
  assert.ok(env.service.store.listAudit(120).some((entry) => entry.kind === "runner.finished"));

  const loop = env.service.registry.createRunner({
    kind: "loop",
    title: "One bounded cycle",
    objective: "Explain what is in this project.",
    workspaceId: workspace.id,
    mode: "ask",
    access: "auto",
    route: "private",
    maxIterations: 1,
    maxMinutes: 5,
    exitCondition: "The project is explained.",
  });
  env.service.registry.startRunner(loop.id);
  const loopDone = await waitFor(() => {
    const current = env.service.registry.getRunner(loop.id);
    return current && current.status !== "running" ? current : undefined;
  });
  assert.equal(loopDone.status, "done", loopDone.lastError);
  assert.equal(loopDone.iterations, 1);
  assert.match(loopDone.stopReason ?? "", /max iterations/i);

  const scheduled = env.service.registry.createRunner({
    kind: "loop",
    title: "Scheduled loop",
    objective: "Explain what is in this project.",
    workspaceId: workspace.id,
    mode: "ask",
    access: "auto",
    route: "private",
    maxIterations: 1,
    maxMinutes: 5,
    schedule: { kind: "every", minutes: 60 },
  });
  env.service.registry.startRunner(scheduled.id);
  const scheduledFirst = await waitFor(() => {
    const current = env.service.registry.getRunner(scheduled.id);
    return current && current.status === "idle" && current.finishedAt ? current : undefined;
  });
  assert.equal(scheduledFirst.turns, 1);
  env.service.registry.startRunner(scheduled.id);
  const scheduledSecond = await waitFor(() => {
    const current = env.service.registry.getRunner(scheduled.id);
    return current && current.status === "idle" && current.lastRunId && current.lastRunId !== scheduledFirst.lastRunId ? current : undefined;
  });
  assert.equal(scheduledSecond.turns, 1);
  assert.equal(scheduledSecond.iterations, 1);
  assert.ok(scheduledSecond.nextRunAt && scheduledSecond.nextRunAt > scheduledSecond.finishedAt!);

  const budget = env.service.registry.createRunner({
    kind: "loop",
    title: "Budgeted loop",
    objective: "Explain what is in this project.",
    workspaceId: workspace.id,
    mode: "ask",
    access: "auto",
    route: "private",
    maxIterations: 3,
    maxMinutes: 5,
    budgetTokens: 1,
  });
  env.service.registry.startRunner(budget.id);
  const budgetDone = await waitFor(() => {
    const current = env.service.registry.getRunner(budget.id);
    return current && current.status !== "running" ? current : undefined;
  });
  assert.equal(budgetDone.status, "done", budgetDone.lastError);
  assert.match(budgetDone.stopReason ?? "", /budget|max iterations/i);

  const stoppable = env.service.registry.createRunner({
    kind: "mission",
    title: "Stoppable mission",
    objective: "Explain what is in this project.",
    workspaceId: workspace.id,
    mode: "ask",
    access: "auto",
    route: "private",
    maxTurns: 3,
  });
  env.service.registry.stopRunner(stoppable.id);
  assert.equal(env.service.registry.getRunner(stoppable.id)?.status, "stopped");
  assert.match(env.service.registry.getRunner(stoppable.id)?.stopReason ?? "", /stopped by owner/i);
  assert.equal(env.service.registry.deleteRunner(stoppable.id), true);
});

test("skills settings, scope, auto-load, import/export and harness settings are enforced", async (t) => {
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

  const skill = env.service.skills.createSkill({
    name: "Plan Helper",
    description: "Use only while planning.",
    body: "# Plan helper\n\nList the files and the smallest safe change.",
    appliesTo: { modes: ["plan"] },
    autoLoad: true,
  });
  assert.equal(skill.enabled, true);
  assert.equal(skill.autoLoad, true);
  env.service.skills.testSkill(skill.id);
  env.service.skills.activateSkill(skill.id);

  const buildSession = env.service.sessions.createSession(workspace.id);
  const buildHandle = env.service.runControl.startTurn(buildSession.id, { text: "Explain what is in this project.", mode: "build", access: "ask", route: "private" });
  await env.service.runControl.waitForRun(buildHandle.runId);
  const buildContext = env.service.store.listEvents(buildSession.id).find((event) => event.type === "note" && event.data.kind === "context");
  assert.ok(!(buildContext?.data.skills as string[]).includes("plan-helper"));

  const planSession = env.service.sessions.createSession(workspace.id);
  const planHandle = env.service.runControl.startTurn(planSession.id, { text: "Explain what is in this project.", mode: "plan", access: "ask", route: "private" });
  await env.service.runControl.waitForRun(planHandle.runId);
  const planContext = env.service.store.listEvents(planSession.id).find((event) => event.type === "note" && event.data.kind === "context");
  assert.ok((planContext?.data.skills as string[]).includes("plan-helper"));

  const beforeUpdate = env.service.store.getSkill(skill.id);
  assert.ok(beforeUpdate);
  const updated = env.service.skills.updateSkill(skill.id, { body: "# Plan helper\n\nList files, risks and the smallest safe change." });
  assert.equal(updated.version, beforeUpdate.version + 1);
  assert.equal(updated.status, "draft");
  const exported = env.service.skills.exportSkill(skill.id);
  assert.match(exported, /name: plan-helper/);
  assert.match(exported, /List files, risks/);
  const imported = env.service.skills.importSkill("---\nname: imported-check\ndescription: Imported skill\n---\n\n# Imported check\n\nRun the focused test before you finish.\n");
  assert.equal(imported.name, "imported-check");
  assert.equal(imported.status, "draft");
  assert.throws(() => env.service.skills.createSkill({ name: "leak", description: "bad", body: "# Leak\n\nsk-abcdefghijklmnopqrstuvwx" }), /secret/i);

  const harness = env.service.updateHarness({ defaultMode: "plan", helperConcurrency: 3, skillAutoLoad: false });
  assert.equal(harness.defaultMode, "plan");
  assert.equal(harness.helperConcurrency, 3);
  assert.equal(harness.skillAutoLoad, false);
  assert.equal(env.service.config.config.defaults.mode, "plan");
  assert.ok(env.service.store.listAudit(120).some((entry) => entry.kind === "harness.update"));
  const defaultSession = env.service.sessions.createSession(workspace.id);
  const defaultHandle = env.service.runControl.startTurn(defaultSession.id, { text: "Explain what is in this project.", access: "ask", route: "private" });
  const defaultRun = env.service.store.listSessionRuns(defaultSession.id).find((run) => run.id === defaultHandle.runId);
  assert.equal(defaultRun?.mode, "plan");
  await env.service.runControl.waitForRun(defaultHandle.runId);
});

test("parallel lanes run in isolated copies, merge with checkpoints, and revert cleanly", async (t) => {
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
  });
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE);
  await withPath(join(tmp.dir, "bin"), async () => {
    const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, true, proof.message);
    const before = readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8");
    const lanes = await env.service.registry.runLanes([
      { helperId: "claude", prompt: "Fix the failing test in this project.", workspaceId: workspace.id, mode: "build", title: "Claude lane" },
      { helperId: "freebuff", prompt: "This blocked helper must not launch.", workspaceId: workspace.id, mode: "build" },
    ]);
    assert.equal(lanes.length, 1);
    assert.equal(lanes[0].helperId, "claude");
    const done = await waitFor(() => {
      const current = env.service.registry.getLane(lanes[0].id);
      return current && current.status !== "running" && current.status !== "queued" ? current : undefined;
    });
    assert.equal(done.status, "done", done.error);
    assert.ok(done.changedFiles.includes("helper.txt"));
    assert.ok(done.changedFiles.includes("src/calc.mjs"));
    assert.equal(readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8"), before, "lane must not touch the workspace before merge");
    assert.equal(existsSync(join(fixture.dir, "helper.txt")), false);

    const merged = env.service.registry.mergeLane(done.id);
    assert.equal(merged.status, "merged");
    assert.match(readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8"), /return a \+ b;/);
    assert.equal(existsSync(join(fixture.dir, "helper.txt")), true);

    const reverted = env.service.registry.revertLane(done.id);
    assert.equal(reverted.restored, 2);
    assert.equal(readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8"), before);
    assert.equal(existsSync(join(fixture.dir, "helper.txt")), false);

    const scores = env.service.registry.helperScoreboard();
    const claudeScore = scores.find((score) => score.helperId === "claude");
    assert.ok(claudeScore && claudeScore.runs >= 1);
    assert.equal(claudeScore.tokens, 1234);
    assert.equal(claudeScore.costUsd, 0.05);
    assert.ok(env.service.store.listAudit(200).some((entry) => entry.kind === "lane.merged"));
    assert.ok(env.service.store.listAudit(200).some((entry) => entry.kind === "lane.reverted"));
  });
});

test("a failed scheduled runner waits for its next slot instead of retrying every tick", async (t) => {
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
  });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  let starts = 0;
  const manager = new RunnerManager({
    store: env.service.store,
    config: env.service.config,
    createSession: (workspaceId, title) => env.service.sessions.createSession(workspaceId, title),
    startTurn: () => {
      starts += 1;
      throw new Error("simulated turn failure");
    },
    waitForRun: async () => {
      throw new Error("waitForRun must not run after a failed start");
    },
    audit: () => {},
    emit: () => {},
    autonomyState: () => ({ stopped: false, stopFile: "" }),
  });
  const runner = manager.create({
    kind: "loop",
    title: "Failing scheduled loop",
    objective: "Run a cycle.",
    workspaceId: workspace.id,
    mode: "ask",
    access: "auto",
    route: "private",
    schedule: { kind: "every", minutes: 60 },
  });
  manager.start(runner.id);
  const failed = await waitFor(() => {
    const current = manager.get(runner.id);
    return current && current.status === "idle" && current.lastError ? current : undefined;
  });
  assert.match(failed.lastError ?? "", /simulated turn failure/);
  assert.equal(failed.status, "idle");
  assert.ok(failed.nextRunAt && failed.nextRunAt > failed.updatedAt);
  assert.equal(starts, 1);
  manager.tick();
  await sleep(150);
  assert.equal(starts, 1);
  env.service.registry.deleteRunner(runner.id);
});

test("wrapped apps require explicit grants, refuse Freebuff launch, and pass handoff canaries", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const apps = env.service.apps.listWrappedApps();
  const freebuff = apps.find((app) => app.manifest.id === "freebuff");
  assert.ok(freebuff);
  assert.equal(freebuff.status, "user-only");
  assert.equal(freebuff.manifest.automationAllowed, false);
  assert.throws(() => env.service.apps.handoffWrappedApp("freebuff", { command: "sh -c 'printf canary'" }), /user-operated only/i);
  const freebuffProof = await env.service.apps.proveWrappedApp("freebuff");
  assert.equal(freebuffProof.ok, true);
  assert.equal(freebuffProof.receipt.canary, true);

  assert.throws(() => env.service.apps.handoffWrappedApp("browser-handoff", { url: "https://example.invalid/" }), /grant/i);
  const grant = env.service.apps.grantWrappedApp("browser-handoff", ["handoff"], 5);
  const handoff = env.service.apps.handoffWrappedApp("browser-handoff", { url: "https://example.invalid/faraday-handoff-canary", open: false });
  assert.equal(handoff.kind, "browser");
  assert.equal(handoff.status, "open");
  const closed = env.service.apps.closeHandoff(handoff.id);
  assert.equal(closed.status, "closed");
  assert.ok(env.service.apps.revokeWrappedAppGrant(grant.id)?.revokedAt);

  env.service.setAutonomyStopped(true);
  const stopGrant = env.service.apps.grantWrappedApp("browser-handoff", ["handoff"], 5);
  assert.throws(() => env.service.apps.handoffWrappedApp("browser-handoff", { url: "https://example.invalid/" }), /STOP/);
  env.service.apps.revokeWrappedAppGrant(stopGrant.id);
  env.service.setAutonomyStopped(false);

  const terminalProof = await env.service.apps.proveWrappedApp("terminal-handoff");
  assert.equal(terminalProof.ok, true, terminalProof.detail);
  assert.equal(terminalProof.receipt.canary, true);
  assert.ok(env.service.store.listAudit(200).some((entry) => entry.kind === "app.prove"));
});

test("harness defaults, full-access phrase, lane safety and wrapped-app STOP are enforced", async (t) => {
  const previous = process.env.FARADAY_FORCE_DEMO;
  process.env.FARADAY_FORCE_DEMO = "1";
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
    if (previous === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previous;
  });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });

  assert.throws(() => env.service.updateHarness({ defaultAccess: "full" }), /Type exactly/);
  assert.throws(() => env.service.registry.createRunner({ objective: "Explain the project.", workspaceId: workspace.id, access: "full" }), /Type exactly/);
  const harness = env.service.updateHarness({ defaultAccess: "auto", defaultRoute: "private", maxSteps: 3, compactionThreshold: 0.4 });
  assert.equal(harness.defaultAccess, "auto");
  assert.equal(env.service.config.config.preferences.access, "auto");
  assert.equal(env.service.config.config.preferences.route, "private");
  const job = env.service.scheduler.createJob({ title: "Defaults job", prompt: "Explain this project.", workspaceId: workspace.id });
  assert.equal(job.access, "auto");
  assert.equal(job.route, "private");
  assert.equal(job.mode, harness.defaultMode);
  assert.throws(() => env.service.scheduler.createJob({ title: "Full job", prompt: "Explain this project.", workspaceId: workspace.id, access: "full" }), /Type exactly/);
  assert.throws(() => env.service.scheduler.updateJob(job.id, { access: "full" }), /Type exactly/);
  const session = env.service.sessions.createSession(workspace.id);
  assert.throws(() => env.service.runControl.startTurn(session.id, { text: "Explain what is in this project.", mode: "ask", access: "full", route: "private" }), /Type exactly/);
  const handle = env.service.runControl.startTurn(session.id, { text: "Explain what is in this project." });
  const run = env.service.store.listSessionRuns(session.id).find((item) => item.id === handle.runId);
  assert.equal(run?.mode, harness.defaultMode);
  assert.equal(run?.access, "auto");
  assert.equal(run?.route, "private");
  await env.service.runControl.waitForRun(handle.runId);
  const context = env.service.store.listEvents(session.id).find((event) => event.type === "note" && event.data.kind === "context");
  const window = env.service.config.config.models.localContextWindow;
  assert.equal(context?.data.budgetTokens, Math.max(2000, Math.floor(window * 0.4)));
  const fullHandle = env.service.runControl.startTurn(session.id, { text: "Explain what is in this project.", mode: "ask", access: "full", route: "private", confirmFull: FULL_ACCESS_PHRASE });
  const fullResult = await env.service.runControl.waitForRun(fullHandle.runId);
  assert.equal(fullResult.status, "done", fullResult.error);
  env.service.scheduler.deleteJob(job.id);

  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE);
  await withPath(join(tmp.dir, "bin"), async () => {
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, true, proof.message);
    assert.ok(env.service.registry.routeHelpers("build").includes("claude"));

    env.service.setAutonomyStopped(true);
    assert.throws(() => env.service.registry.startLane({ helperId: "claude", prompt: "Fix the failing test.", workspaceId: workspace.id, mode: "build" }), /STOP/);
    env.service.setAutonomyStopped(false);
    // Keyword and private-folder blocks only apply with privacy checks on (the default).
    env.service.updatePrivacy({ checks: true });
    assert.throws(() => env.service.registry.startLane({ helperId: "claude", prompt: "Use sk-abcdefghijklmnopqrstuvwx here.", workspaceId: workspace.id, mode: "build" }), /Privacy checks blocked/);
    env.service.sessions.setWorkspacePrivate(workspace.id, true);
    assert.throws(() => env.service.registry.startLane({ helperId: "claude", prompt: "Fix the failing test.", workspaceId: workspace.id, mode: "build" }), /Private workspaces/);
    env.service.sessions.setWorkspacePrivate(workspace.id, false);

    env.service.updateHarness({ helperConcurrency: 1 });
    const running = env.service.registry.runLanes([
      { helperId: "claude", prompt: "Fix the failing test.", workspaceId: workspace.id, mode: "build", title: "Cap one" },
      { helperId: "claude", prompt: "Fix the failing test.", workspaceId: workspace.id, mode: "build", title: "Cap two" },
    ]);
    await sleep(150);
    assert.ok(env.service.registry.listLanes().filter((lane) => lane.status === "running").length <= 1);
    const capped = await running;
    assert.equal(capped.length, 2);
    assert.ok(capped.every((lane) => lane.status === "done"));

    const failed = await env.service.registry.runLanes([
      { helperId: "claude", prompt: "FAIL_LANE one", workspaceId: workspace.id, mode: "build" },
      { helperId: "claude", prompt: "FAIL_LANE two", workspaceId: workspace.id, mode: "build" },
      { helperId: "claude", prompt: "FAIL_LANE three", workspaceId: workspace.id, mode: "build" },
    ]);
    assert.equal(failed.length, 3);
    assert.ok(failed.every((lane) => lane.status === "failed"));
    assert.throws(() => env.service.registry.startLane({ helperId: "claude", prompt: "Fix the failing test.", workspaceId: workspace.id, mode: "build" }), /Circuit breaker/);
  });

  const browserGrant = env.service.apps.grantWrappedApp("browser-handoff", ["handoff"], 5);
  assert.throws(() => env.service.apps.handoffWrappedApp("browser-handoff", { url: "https://example.invalid/sk-abcdefghijklmnopqrstuvwx", open: false }), /Privacy checks blocked/);
  env.service.apps.revokeWrappedAppGrant(browserGrant.id);

  const terminalGrant = env.service.apps.grantWrappedApp("terminal-handoff", ["handoff"], 5);
  const terminal = env.service.apps.handoffWrappedApp("terminal-handoff", { command: "sh -c 'cat'" });
  const terminalManifest = env.service.apps.wrappedAppManifests().find((item) => item.id === "terminal-handoff");
  assert.ok(terminalManifest);
  terminalManifest.rateLimitPerMinute = 1;
  env.service.inputHandoff(terminal.id, "hello\n");
  assert.throws(() => env.service.inputHandoff(terminal.id, "again\n"), /rate limit/);
  terminalManifest.rateLimitPerMinute = 0;
  env.service.setAutonomyStopped(true);
  assert.equal(env.service.store.getHandoff(terminal.id)?.status, "closed");
  assert.throws(() => env.service.inputHandoff(terminal.id, "more\n"), /closed|STOP/);
  env.service.setAutonomyStopped(false);
  env.service.apps.revokeWrappedAppGrant(terminalGrant.id);

  const revokedGrant = env.service.apps.grantWrappedApp("terminal-handoff", ["handoff"], 5);
  const revoked = env.service.apps.handoffWrappedApp("terminal-handoff", { command: "sh -c 'cat'" });
  env.service.apps.revokeWrappedAppGrant(revokedGrant.id);
  assert.throws(() => env.service.inputHandoff(revoked.id, "hello\n"), /grant/);
  env.service.apps.closeHandoff(revoked.id);
});

import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createFakeServer } from "./helpers/fakeServer.ts";
import { dirname, join } from "node:path";
import { FULL_ACCESS_PHRASE } from "../packages/protocol/src/index.ts";
import { tempDir, makeService, copyFixture } from "./helpers.ts";

test("memory saves, searches, screens secrets, exports and deletes", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const fact = env.service.addFact({ text: "The owner prefers small focused changes.", scope: "personal" });
  assert.equal(fact.scope, "personal");
  assert.ok(env.service.memory.searchText("focused").includes("small focused changes"));
  assert.throws(() => env.service.addFact({ text: "key is sk-abcdefghijklmnopqrstuvwx" }), /secret/i);
  assert.equal(env.service.store.listFacts().length, 1);
  const exported = env.service.memory.exportAll();
  assert.ok(exported.dir && existsSync(join(exported.dir, "USER.md")));
  assert.match(readFileSync(join(exported.dir, "USER.md"), "utf8"), /small focused changes/);
  assert.match(exported.files["MEMORY.md"], /MEMORY/);
  assert.equal(env.service.deleteFact(fact.id), true);
  assert.equal(env.service.deleteFact(fact.id), false);
  assert.equal(env.service.store.listFacts().length, 0);
});

test("skills must be tested before they activate", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const skills = env.service.store.listSkills();
  assert.ok(skills.length >= 3);
  assert.ok(skills.some((s) => s.name === "verify-change" && s.status === "tested"));
  const skill = env.service.skills.createSkill({ name: "Release Notes", description: "Write release notes from a diff", body: "# Release notes\n\nSummarize changes from the diff.\n" });
  assert.equal(skill.name, "release-notes");
  assert.equal(skill.status, "draft");
  assert.throws(() => env.service.skills.activateSkill(skill.id), /test/i);
  const tested = env.service.skills.testSkill(skill.id);
  assert.equal(tested.status, "tested");
  assert.equal(tested.version, 2);
  assert.equal(env.service.skills.activateSkill(skill.id).status, "active");
  assert.equal(env.service.skills.retireSkill(skill.id).status, "retired");
  const bad = env.service.skills.createSkill({ name: "Bad", description: "No", body: "tiny" });
  assert.throws(() => env.service.skills.testSkill(bad.id), /failed/i);
  assert.ok(env.service.memory.learningProposals().some((p) => p.id === "learn_verify_change"));
});

test("active skills enter the run context and record last use", async (t) => {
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
  const verify = env.service.store.listSkills().find((skill) => skill.name === "verify-change");
  assert.ok(verify);
  env.service.skills.activateSkill(verify.id);
  const session = env.service.sessions.createSession(workspace.id);
  const handle = env.service.runControl.startTurn(session.id, {
    text: "Explain what is in this project.",
    mode: "ask",
    access: "ask",
    route: "private",
  });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const contextNote = env.service.store
    .listEvents(session.id)
    .find((event) => event.type === "note" && event.data.kind === "context");
  assert.ok(Array.isArray(contextNote?.data.skills));
  assert.ok((contextNote?.data.skills as string[]).includes("verify-change"));
  assert.ok(env.service.store.listSkills().find((skill) => skill.name === "verify-change")?.lastUsedAt);

  env.service.skills.retireSkill(verify.id);
  const second = env.service.sessions.createSession(workspace.id);
  const secondHandle = env.service.runControl.startTurn(second.id, {
    text: "Explain what is in this project.",
    mode: "ask",
    access: "ask",
    route: "private",
  });
  const secondResult = await env.service.runControl.waitForRun(secondHandle.runId);
  assert.equal(secondResult.status, "done", secondResult.error);
  const secondNote = env.service.store
    .listEvents(second.id)
    .find((event) => event.type === "note" && event.data.kind === "context");
  assert.ok(!(secondNote?.data.skills as string[]).includes("verify-change"));
});

test("a subagent explores read-only, reports in the timeline and changes no files", async (t) => {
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
  const before = readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8");
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  let approvalsAsked = 0;
  const handle = env.service.runControl.startTurn(
    session.id,
    { text: "Use a subagent to inspect this project.", mode: "build", access: "ask", route: "private" },
    {
      approve: async () => {
        approvalsAsked++;
        return "deny";
      },
    },
  );
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(approvalsAsked, 0);
  assert.match(result.text, /Subagent report/i);
  assert.equal(readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8"), before);
  const events = env.service.store.listEvents(session.id);
  assert.ok(events.some((event) => event.type === "tool.requested" && event.data.name === "subagent"));
  const subNote = events.find((event) => event.type === "note" && event.data.kind === "subagent");
  assert.ok(subNote);
  assert.equal(subNote.data.role, "explore");
  assert.ok(Number(subNote.data.steps) >= 1);
  assert.match(String(subNote.data.text), /files/i);
  assert.ok(env.service.store.listAudit(30).some((entry) => entry.kind === "subagent.run"));
  assert.ok(env.service.store.listMetrics(30).some((metric) => metric.meta?.subagent === true));
});

test("jobs schedule, run a plan job, and respect STOP", async (t) => {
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
  const job = env.service.scheduler.createJob({
    title: "Nightly plan",
    prompt: "Plan the test fix",
    workspaceId: workspace.id,
    schedule: { kind: "every", minutes: 30 },
    mode: "plan",
    access: "ask",
    route: "private",
  });
  assert.equal(job.enabled, true);
  assert.ok(job.nextRunAt && job.nextRunAt > Math.floor(Date.now() / 1000));
  const handle = env.service.scheduler.runJobNow(job.id);
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(env.service.store.getJob(job.id)?.lastSessionId, handle.sessionId);
  assert.equal(env.service.store.getJob(job.id)?.lastStatus, "done");
  assert.ok(env.service.store.listArtifacts(handle.sessionId).some((a) => a.kind === "plan"));
  assert.ok(env.service.store.getJob(job.id)?.lastRunAt);

  // A disabled job is not due; STOP halts scheduler runs.
  const once = env.service.scheduler.createJob({
    title: "One shot",
    prompt: "Plan again",
    workspaceId: workspace.id,
    schedule: { kind: "once", at: Math.floor(Date.now() / 1000) - 5 },
    mode: "plan",
    access: "ask",
    route: "private",
  });
  assert.ok(once.id);
  assert.equal(env.service.autonomyState().stopped, false);
  const stopped = env.service.setAutonomyStopped(true);
  assert.equal(stopped.stopped, true);
  assert.equal(existsSync(join(env.dataDir, "STOP")), true);
  env.service.scheduler.schedulerTick();
  assert.equal(env.service.store.getJob(once.id)?.lastRunAt, undefined);
  assert.equal(env.service.canExecuteAutonomously(true), false);
  assert.equal(env.service.ops.brief().lines.find((line) => line.label === "Automations")?.text.includes("STOP is on"), true);
  const resumed = env.service.setAutonomyStopped(false);
  assert.equal(resumed.stopped, false);
  assert.equal(existsSync(join(env.dataDir, "STOP")), false);
  assert.equal(env.service.canExecuteAutonomously(true), true);
  const audit = env.service.store.listAudit(50);
  assert.ok(audit.some((entry) => entry.kind === "autonomy.stop"));
  assert.ok(audit.some((entry) => entry.kind === "autonomy.resume"));
  assert.equal(env.service.scheduler.deleteJob(job.id), true);
  assert.equal(env.service.sessions.getSession(job.id), undefined);
});

test("knowledge documents are retrieved into context and can be deleted", async (t) => {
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
  const doc = env.service.memory.addKnowledge({ title: "Release checklist", body: "Run the test suite before a release." });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  const handle = env.service.runControl.startTurn(session.id, {
    text: "What does the release checklist say?",
    mode: "ask",
    access: "ask",
    route: "private",
  });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const contextNote = env.service.store.listEvents(session.id).find((event) => event.type === "note" && event.data.kind === "context");
  assert.deepEqual(contextNote?.data.knowledge, ["Release checklist"]);
  assert.equal(env.service.deleteKnowledge(doc.id), true);
  assert.equal(env.service.deleteKnowledge(doc.id), false);
  assert.ok(env.service.store.listAudit(30).some((entry) => entry.kind === "knowledge.delete"));
});

test("web_fetch fetches a page through approval and labels it untrusted", async (t) => {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  const previousLocal = process.env.FARADAY_ALLOW_LOCAL_FETCH;
  process.env.FARADAY_FORCE_DEMO = "1";
  process.env.FARADAY_ALLOW_LOCAL_FETCH = "1";
  const page = createFakeServer((_req, res) => {
    res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
    res.end("<html><head><title>Local page</title><script>evil()</script></head><body><h1>Local page</h1><p>Hello fetch</p></body></html>");
  });
  await new Promise<void>((resolve) => page.listen(0, "127.0.0.1", () => resolve()));
  const address = page.address();
  assert.ok(address && typeof address === "object");
  const fixture = copyFixture();
  const env = await makeService();
  t.after(async () => {
    await new Promise<void>((resolve) => page.close(() => resolve()));
    env.cleanup();
    fixture.cleanup();
    if (previousDemo === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previousDemo;
    if (previousLocal === undefined) delete process.env.FARADAY_ALLOW_LOCAL_FETCH;
    else process.env.FARADAY_ALLOW_LOCAL_FETCH = previousLocal;
  });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  let approvalsAsked = 0;
  let approvedTool = "";
  const handle = env.service.runControl.startTurn(
    session.id,
    { text: `Fetch http://127.0.0.1:${address.port}/ and summarize it.`, mode: "ask", access: "ask", route: "auto" },
    {
      approve: async (action) => {
        approvalsAsked++;
        approvedTool = action.tool;
        return "once";
      },
    },
  );
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(approvalsAsked, 1);
  assert.equal(approvedTool, "web_fetch");
  assert.match(result.text, /Untrusted web content/);
  assert.match(result.text, /Local page/);
  assert.match(result.text, /Hello fetch/);
  assert.ok(!result.text.includes("evil()"));
  const events = env.service.store.listEvents(session.id);
  assert.ok(events.some((event) => event.type === "tool.requested" && event.data.name === "web_fetch"));
  assert.ok(events.some((event) => event.type === "tool.finished" && event.data.name === "web_fetch" && event.data.ok === true));
});

test("outbox drafts stay drafts because outbound mail is not available", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const draft = env.service.createDraft({ to: "owner@example.com", subject: "Hello", body: "Draft body" });
  assert.equal(draft.status, "draft");
  assert.throws(() => env.service.sendDraft(draft.id, "send"), /Type exactly "SEND"/);
  assert.throws(() => env.service.sendDraft(draft.id, "SEND"), /not available yet.*no mail transport/i);
  const kept = env.service.store.getDraft(draft.id);
  assert.equal(kept?.status, "draft");
  assert.equal(kept?.sentAt, undefined);
  const audit = env.service.store.listAudit(20);
  assert.ok(audit.some((a) => a.kind === "outbox.send_unavailable"));
  assert.ok(!audit.some((a) => a.kind === "owner_act.send"));
  assert.equal(env.service.deleteDraft(draft.id), true);
  assert.ok(env.service.store.listAudit(20).some((a) => a.kind === "outbox.delete"));
});

test("preferences enforce Full access confirmation and depth defaults", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  assert.throws(() => env.service.updatePreferences({ access: "full" }), /Type exactly/);
  assert.equal(env.service.config.config.preferences.access, "ask");
  const full = env.service.updatePreferences({ access: "full" }, FULL_ACCESS_PHRASE);
  assert.equal(full.access, "full");
  const guided = env.service.updatePreferences({ depth: "guided", access: undefined });
  assert.equal(guided.depth, "guided");
  assert.equal(guided.access, "ask");
  const expert = env.service.updatePreferences({ depth: "expert" });
  assert.equal(expert.access, "auto");
  const commands = env.service.config.snapshot();
  assert.deepEqual(Object.keys(commands.files).sort(), ["agents.json", "automations.json", "faraday.json", "models.json"]);
});

test("packs, connectors and devices store honest states", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const packs = env.service.connections.listPacks();
  assert.ok(packs.some((p) => p.id === "voice-live" && p.enabled));
  assert.ok(packs.some((p) => p.id === "desktop-control" && p.status === "unavailable"));
  const disabled = env.service.connections.togglePack("web-helpers", true);
  assert.equal(disabled.find((p) => p.id === "web-helpers")?.enabled, true);
  assert.throws(() => env.service.connections.togglePack("desktop-control", true), /not available/i);
  assert.equal(env.service.connections.listPacks().find((p) => p.id === "desktop-control")?.enabled, false);
  assert.equal(env.service.registry.listConnectors().find((c) => c.id === "mcp-local")?.enabled, false);
  assert.throws(() => env.service.registry.toggleConnector("google-accounts", true), /credentials/);
  assert.throws(() => env.service.registry.toggleConnector("mcp-local", true), /not available in this version/i);
  assert.equal(env.service.registry.listConnectors().find((c) => c.id === "mcp-local")?.enabled, false);
  const connectors = env.service.registry.addConnector({ name: "My MCP server", kind: "mcp" });
  assert.ok(connectors.some((c) => c.name === "My MCP server"));
  const pairing = env.service.registry.createPairing("Owner phone", "phone");
  assert.ok(pairing.token.length > 20);
  assert.match(pairing.note, /will not be shown again/);
  const devices = env.service.registry.listDevices();
  assert.ok(devices.some((d) => d.id === pairing.device.id));
  const revoked = env.service.registry.revokeDevice(pairing.device.id);
  assert.equal(revoked.find((d) => d.id === pairing.device.id)?.revoked, true);
  const audit = env.service.store.listAudit(50);
  for (const kind of ["pack.toggle", "connector.add", "connector.toggle_unavailable", "device.pair", "device.revoke"]) {
    assert.ok(audit.some((a) => a.kind === kind), `missing audit entry ${kind}`);
  }
});

test("passports, helpers and doctor report measured status", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const passports = env.service.passports.list();
  assert.equal(passports.find((p) => p.subjectId === "faraday-demo")?.status, "proven");
  assert.equal(passports.find((p) => p.subjectId === "cloud-fence")?.status, "proven");
  const sandbox = passports.find((p) => p.subjectType === "sandbox");
  assert.ok(sandbox);
  assert.ok(["proven", "unavailable"].includes(sandbox.status));
  const helpers = env.service.connections.listHelpers();
  assert.ok(helpers.length >= 8);
  for (const helper of helpers) {
    assert.ok(["available", "unavailable", "experimental"].includes(helper.status));
    if (helper.status !== "available") assert.notEqual(helper.reviewProof.status, "proven");
  }
  const previousProbe = process.env.FARADAY_NO_HELPER_PROBE;
  process.env.FARADAY_NO_HELPER_PROBE = "1";
  const proof = await env.service.connections.proveHelperReview("claude");
  if (previousProbe === undefined) delete process.env.FARADAY_NO_HELPER_PROBE;
  else process.env.FARADAY_NO_HELPER_PROBE = previousProbe;
  assert.equal(typeof proof.ok, "boolean");
  assert.ok(env.service.store.listAudit(50).some((a) => a.kind === "helper.prove"));
  const health = await env.service.ops.health();
  assert.ok(Array.isArray(health.checks) && health.checks.length >= 5);
  assert.ok(health.checks.some((c) => c.id === "cloud-fence" && c.ok));
});

test("operations checks, backup and watchman work on the data and a workspace", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const env = await makeService();
  t.after(env.cleanup);
  const workspaceDir = join(tmp.dir, "project");
  mkdirSync(join(workspaceDir, "src"), { recursive: true });
  writeFileSync(join(workspaceDir, "src", "ok.txt"), "clean text\n", "utf8");
  writeFileSync(join(workspaceDir, "src", "oops.txt"), "key = sk-abcdefghijklmnopqrstuvwx\n", "utf8");
  const workspace = env.service.sessions.addWorkspace({ path: workspaceDir });
  const check = await env.service.ops.opsCheck();
  assert.ok(check.checks.some((c) => c.id === "machine"));
  const backup = env.service.ops.opsBackup();
  assert.equal(backup.ok, true);
  assert.ok(existsSync(backup.path));
  assert.ok(backup.bytes > 0);
  const watchman = env.service.ops.opsWatchman(workspace.id);
  assert.equal(watchman.ok, false);
  assert.ok(watchman.findings.some((f) => f.rule.includes("key")));
});

test("workspace privacy forces private routing and workspace paths are validated", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const env = await makeService();
  t.after(env.cleanup);
  assert.throws(() => env.service.sessions.addWorkspace({ path: join(tmp.dir, "missing") }), /does not exist/);
  const workspace = env.service.sessions.addWorkspace({ path: tmp.dir, private: true, name: "Private client" });
  assert.equal(workspace.private, true);
  const session = env.service.sessions.createSession(workspace.id);
  assert.equal(session.workspaceId, workspace.id);
  const exported = env.service.bootstrap(0);
  assert.ok(exported instanceof Promise);
  const state = await exported;
  assert.equal(state.workspaces.length, 1);
  assert.equal(state.preferences.depth, "standard");
  assert.ok(state.brief.lines.some((l) => l.label === "Waiting for you"));
  assert.ok(state.brief.lines.length >= 4);
  assert.ok(state.routes.length === 4);
  assert.ok(state.packs.length >= 6);
  assert.ok(state.agents.length >= 6);
});

test("config snapshot shows four readable config files", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const files = env.service.config.snapshot().files;
  assert.deepEqual(Object.keys(files).sort(), ["agents.json", "automations.json", "faraday.json", "models.json"]);
  for (const content of Object.values(files)) {
    assert.doesNotThrow(() => JSON.parse(content));
  }
});

test("the brief's empty states describe status without CLI instructions", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  for (const line of env.service.ops.brief().lines) {
    assert.doesNotMatch(line.text, /\bfaraday\b/, `${line.label} brief text should not mention the CLI: ${line.text}`);
  }
});

test("a second service on the same data dir does not close out a run or approval the daemon still owns", async (t) => {
  const { FaradayService } = await import("../packages/kernel/src/index.ts");
  const env = await makeService();
  t.after(() => rmSync(dirname(env.dataDir), { recursive: true, force: true }));
  const fixture = copyFixture();
  t.after(fixture.cleanup);
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  env.service.store.createRun({
    id: "run_live",
    sessionId: session.id,
    workspaceId: workspace.id,
    status: "acting",
    mode: "build",
    access: "ask",
    route: "auto",
    model: "demo",
    prompt: "Edit the calc helper",
    startedAt: 1,
  });
  env.service.store.createApproval({
    id: "apr_live",
    sessionId: session.id,
    runId: "run_live",
    action: { kind: "write", tool: "fs_patch", summary: "Edit calc", preview: { kind: "text", body: "" }, effects: {}, dataClasses: [], reversible: true, risk: "low", ownerAct: false, args: {} } as never,
    status: "pending",
    createdAt: 1,
    expiresAt: Math.floor(Date.now() / 1000) + 600,
  });

  // A CLI command opens the same database while the daemon is live. It must not touch the daemon's run or approval.
  const cli = new FaradayService({ dataDir: env.dataDir, seedSample: false, startScheduler: false });
  t.after(() => cli.close());
  await cli.init();
  assert.equal(cli.store.getRun("run_live")?.status, "acting");
  assert.equal(cli.store.getApproval("apr_live")?.status, "pending");
});

test("helper lanes left running by a daemon stop do not hold the helper concurrency cap", async (t) => {
  const { FaradayService } = await import("../packages/kernel/src/index.ts");
  const env = await makeService();
  const fixture = copyFixture();
  t.after(() => rmSync(dirname(env.dataDir), { recursive: true, force: true }));
  t.after(fixture.cleanup);
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const lane = (id: string, status: "running" | "queued") => ({
    id,
    helperId: "helper_demo",
    helperName: "Demo helper",
    title: "Review the calc",
    prompt: "Review the calc helper",
    mode: "review" as const,
    workspaceId: workspace.id,
    status,
    output: "",
    changedFiles: [],
    diff: "",
    skipped: [],
    durationMs: 0,
    createdAt: 1,
  });
  env.service.store.createLane(lane("lane_running", "running"));
  env.service.store.createLane(lane("lane_queued", "queued"));
  env.service.store.createLane(lane("lane_done", "running"));
  env.service.store.updateLane("lane_done", { status: "done" });
  env.service.close();

  const reopened = new FaradayService({ dataDir: env.dataDir, seedSample: false, startScheduler: false, recoverInterrupted: true });
  t.after(() => reopened.close());
  await reopened.init();
  for (const id of ["lane_running", "lane_queued"]) {
    const restored = reopened.store.getLane(id);
    assert.equal(restored?.status, "failed", id);
    assert.match(restored?.error ?? "", /stopped/, id);
  }
  assert.equal(reopened.store.getLane("lane_done")?.status, "done");
});

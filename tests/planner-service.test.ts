// The plan service assembled from real parts: planTask with a fake model, candidates from the seeded
// ledger and the helper registry, routePlan and PlanStore on one ledger database, dispatchPlan with
// fake runners behind the real step gates. Every time is a pinned ISO string.
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import type { RoutedPlan, RoutedStep } from "@faraday/protocol";
import { migrateLedger } from "../packages/kernel/src/ledger/schema.ts";
import { seedRoutingConfig } from "../packages/kernel/src/ledger/seed.ts";
import { LedgerStore } from "../packages/kernel/src/ledger/ledgerStore.ts";
import { PlanService, type StepRunners } from "../packages/kernel/src/planner/planService.ts";
import { makeRunStep } from "../packages/kernel/src/planner/planRunStep.ts";

const NOW = "2026-12-20T12:00:00.000Z";
const TWO_STEPS = JSON.stringify({
  steps: [
    { id: "s1", title: "Summarize this", kind: "research", dependsOn: [] },
    { id: "s2", title: "Build a function", kind: "build", dependsOn: ["s1"] },
  ],
});

type Calls = { helper: string[]; local: string[] };

// Gemini is blocked in the helper registry, so the ready pooled helpers here are agy and copilot.
function setup(reply = TWO_STEPS, ready = ["agy", "copilot"]) {
  const db = new DatabaseSync(":memory:");
  migrateLedger(db);
  seedRoutingConfig(db, NOW);
  const calls: Calls = { helper: [], local: [] };
  const runners: StepRunners = {
    helper: async (id, mode, ctx) => {
      calls.helper.push(`${ctx.step.id}@${id}:${mode}`);
      return `${ctx.step.id} done`;
    },
    local: async (ctx) => {
      calls.local.push(ctx.step.id);
      return `${ctx.step.id} done locally`;
    },
    beginRun: () => "run_test",
    endRun: () => undefined,
    autonomyStopped: () => false,
  };
  const service = new PlanService({
    db,
    plannerModel: () => async () => reply,
    readyProviders: () => new Set(ready),
    runners,
  });
  return { db, ledger: new LedgerStore(db), service, calls, runners };
}

function holds(db: DatabaseSync, planId: string): number {
  return (db.prepare("SELECT COUNT(*) AS n FROM reservation WHERE run_id = ?").get(planId) as { n: number }).n;
}

const input = (chatPrivate = false) => ({ task: "summarize this and then build a function", sessionId: "ses_1", chatPrivate, origin: "owner" as const });

test("a task becomes a proposed plan routed over ready providers, with a verify step on another provider", async () => {
  const { db, service, calls } = setup();
  const plan = await service.create(input(), NOW);
  assert.equal(plan.state, "proposed");
  assert.deepEqual(plan.steps.map((s) => s.id), ["s1", "s2", "s2-verify"]);
  const build = plan.steps[1];
  const verify = plan.steps[2];
  assert.ok(["agy", "copilot"].includes(build.provider));
  assert.ok(["agy", "copilot"].includes(verify.provider));
  assert.notEqual(verify.provider, build.provider);
  assert.deepEqual(calls, { helper: [], local: [] }, "nothing runs before approval");
  assert.equal(holds(db, plan.id), 3);
});

test("a provider that is not ready is never chosen", async () => {
  const { service } = setup(TWO_STEPS, ["copilot", "gemini"]);
  const plan = await service.create(input(), NOW);
  assert.ok(plan.steps.every((s) => s.provider === "copilot"), "gemini is blocked and agy is not ready");
  assert.match(plan.droppedVerify ?? "", /s2/);
});

test("approve dispatches in order through the runners and records usage once per step", async () => {
  const { db, service, calls } = setup();
  const plan = await service.create(input(), NOW);
  const { dispatch } = service.approve(plan.id, NOW);
  const result = await dispatch;
  assert.equal(result.status, "ran");
  assert.deepEqual(calls.helper.map((c) => c.split("@")[0]), ["s1", "s2", "s2-verify"]);
  assert.match(calls.helper[1], /:build$/);
  assert.match(calls.helper[2], /:review$/);
  assert.equal(holds(db, plan.id), 0);
  const keys = db.prepare("SELECT idem_key FROM usage_event ORDER BY idem_key").all() as Array<{ idem_key: string }>;
  assert.deepEqual(keys.map((k) => k.idem_key), [`${plan.id}:s1`, `${plan.id}:s2`, `${plan.id}:s2-verify`]);
  assert.equal(service.view(plan.id)?.plan.state, "done");
  assert.equal(service.view(plan.id)?.lastRun?.status, "ran");
});

test("a private chat keeps every step local and never calls a helper", async () => {
  const { service, calls } = setup(JSON.stringify({ private: false, steps: [{ id: "s1", title: "Sum", kind: "research", dependsOn: [] }] }));
  const plan = await service.create(input(true), NOW);
  assert.equal(plan.private, true);
  assert.ok(plan.steps.every((s) => s.provider === "local"));
  const result = await service.approve(plan.id, NOW).dispatch;
  assert.equal(result.status, "ran");
  assert.deepEqual(calls, { helper: [], local: ["s1"] });
});

test("a private plan cannot be edited onto an outside provider, and unknown providers are refused", async () => {
  const { service } = setup(TWO_STEPS);
  const priv = await service.create(input(true), NOW);
  assert.throws(() => service.editStep(priv.id, "s1", { provider: "copilot" }, NOW), /private/);
  const open = await service.create(input(), NOW);
  assert.throws(() => service.editStep(open.id, "s1", { provider: "evil-cloud" }, NOW), /not a provider/);
});

test("an owner's provider choice runs without asking again while it still has room", async () => {
  const { service, calls } = setup();
  const plan = await service.create(input(), NOW);
  const other = plan.steps[0].provider === "agy" ? "copilot" : "agy";
  service.editStep(plan.id, "s1", { provider: other }, NOW);
  const result = await service.approve(plan.id, NOW).dispatch;
  assert.equal(result.status, "ran");
  assert.equal(calls.helper[0], `s1@${other}:research`);
});

test("a changed route at dispatch sends the plan back for approval and runs nothing", async () => {
  const { db, service, ledger, calls } = setup();
  const plan = await service.create(input(), NOW);
  const first = plan.steps[0].provider;
  const poolId = (db.prepare("SELECT pool_id FROM pool_member WHERE provider = ?").get(first) as { pool_id: string }).pool_id;
  db.prepare(
    `INSERT INTO pool_window (id, pool_id, name, unit, limit_value, limit_source, anchor_kind, length_ms)
     VALUES ('test-cap', ?, 'test cap', 'requests', 3, 'manual', 'fixed', NULL)`,
  ).run(poolId);
  ledger.openWindowInstance("test-cap", "2026-12-20T00:00:00.000Z", "2026-12-21T00:00:00.000Z");
  ledger.recordUsage({ idemKey: "drain", at: NOW, provider: first, model: "*", stepKind: "chat", source: "manual", requests: 5, tokensIn: 0, tokensOut: 0, usd: 0 });
  const result = await service.approve(plan.id, NOW).dispatch;
  assert.equal(result.status, "needs-reapproval");
  assert.deepEqual(calls.helper, []);
  assert.equal(service.view(plan.id)?.plan.state, "proposed");
});

test("the re-check leaves out the plan's own holds, so a tight pool it filled still matches", async () => {
  const { db, ledger, service, calls } = setup(TWO_STEPS, ["copilot"]);
  db.prepare(
    `INSERT INTO pool_window (id, pool_id, name, unit, limit_value, limit_source, anchor_kind, length_ms)
     VALUES ('tight', 'pool-copilot-free', 'tight', 'requests', 2, 'manual', 'fixed', NULL)`,
  ).run();
  ledger.openWindowInstance("tight", "2026-12-20T00:00:00.000Z", "2026-12-21T00:00:00.000Z");
  const plan = await service.create(input(), NOW);
  assert.deepEqual(plan.steps.map((s) => s.provider), ["copilot", "copilot"], "the two holds fill the pool");
  const result = await service.approve(plan.id, NOW).dispatch;
  assert.equal(result.status, "ran");
  assert.equal(calls.helper.length, 2);
});

test("editStep releases the old hold, updates reservedUnits and model, and re-reserves for the new provider", async () => {
  const { db, service } = setup();
  const plan = await service.create(input(), NOW);
  const other = plan.steps[0].provider === "agy" ? "copilot" : "agy";
  const edited = service.editStep(plan.id, "s1", { provider: other }, NOW);
  const s1 = edited.steps.find((s) => s.id === "s1")!;
  assert.equal(s1.provider, other);
  assert.equal(s1.reservedUnits.requests, 1);
  assert.equal(holds(db, plan.id), 3);

  const localEdited = service.editStep(plan.id, "s1", { provider: "local" }, NOW);
  const s1Local = localEdited.steps.find((s) => s.id === "s1")!;
  assert.equal(s1Local.provider, "local");
  assert.equal(s1Local.model, "local");
  assert.equal(s1Local.reservedUnits.requests, 0);
  assert.equal(holds(db, plan.id), 2);
});

test("approving after proposal holds expire succeeds without spurious needs-reapproval", async () => {
  const { service } = setup();
  const plan = await service.create(input(), NOW);
  const later = new Date(Date.parse(NOW) + 15 * 60_000).toISOString();
  const result = await service.approve(plan.id, later).dispatch;
  assert.equal(result.status, "ran");
});

test("reject drops the holds and the plan can no longer be approved", async () => {
  const { db, service } = setup();
  const plan = await service.create(input(), NOW);
  assert.equal(service.reject(plan.id).state, "rejected");
  assert.equal(holds(db, plan.id), 0);
  assert.throws(() => service.approve(plan.id, NOW), /rejected/);
});

test("removing a step drops its hold", async () => {
  const { db, service } = setup();
  const plan = await service.create(input(), NOW);
  const next = service.removeStep(plan.id, "s2-verify");
  assert.deepEqual(next.steps.map((s) => s.id), ["s1", "s2"]);
  assert.equal(holds(db, plan.id), 2);
});

function routed(over: Partial<RoutedStep>): RoutedStep {
  return {
    id: "s1", title: "Step", kind: "research", dependsOn: [], provider: "copilot", model: "*",
    reason: "r", estimate: "e", reservedUnits: { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 }, ...over,
  };
}

function gateHarness(plan: RoutedPlan, ready: string[] = ["copilot"], stopped = false) {
  const { runners, calls } = setup();
  const runStep = makeRunStep({ plan, sessionId: "ses_1", runId: "run_1", runners: { ...runners, autonomyStopped: () => stopped }, ready: new Set(ready), now: NOW });
  return { runStep, calls };
}

const planOf = (steps: RoutedStep[], priv = false): RoutedPlan => ({ id: "p", task: "t", private: priv, origin: "owner", steps, state: "running" });

test("step gates: gui is refused, a private plan never reaches a cloud provider, unready and stopped refuse", async () => {
  const gui = gateHarness(planOf([routed({ kind: "gui" })]));
  const g = await gui.runStep(routed({ kind: "gui" }));
  assert.equal(g.ok, false);
  assert.match(g.detail ?? "", /desktop control is not connected yet/);
  assert.deepEqual(gui.calls.helper, []);

  const priv = gateHarness(planOf([routed({})], true));
  const p = await priv.runStep(routed({}));
  assert.equal(p.ok, false);
  assert.match(p.detail ?? "", /private/);
  assert.deepEqual(priv.calls.helper, []);

  const unready = gateHarness(planOf([routed({ provider: "openrouter" })]));
  const u = await unready.runStep(routed({ provider: "openrouter" }));
  assert.match(u.detail ?? "", /not connected/);

  const stopped = gateHarness(planOf([routed({})]), ["copilot"], true);
  const s = await stopped.runStep(routed({}));
  assert.match(s.detail ?? "", /STOP/);
  assert.deepEqual(stopped.calls.helper, []);
});

test("a helper failure that reads as a usage limit becomes a limit outcome", async () => {
  const { runners } = setup();
  const runStep = makeRunStep({
    plan: planOf([routed({})]),
    sessionId: "ses_1",
    runId: "run_1",
    runners: { ...runners, helper: async () => { throw new Error("Copilot review failed: 429 Too Many Requests, quota exceeded"); } },
    ready: new Set(["copilot"]),
    now: NOW,
  });
  const out = await runStep(routed({}));
  assert.equal(out.kind, "limit");
  assert.equal(out.ok, false);
});

test("a step the gates refuse is not charged to its provider", async () => {
  const gui = JSON.stringify({
    steps: [{ id: "s1", title: "Read the page", kind: "gui", dependsOn: [], gui: { apps: ["firefox"], hostnames: ["example.com"], actions: ["read"] } }],
  });
  const { db, service, calls } = setup(gui);
  const plan = await service.create(input(), NOW);
  assert.notEqual(plan.steps[0].provider, "local", "the gui step is routed to a provider");
  const result = await service.approve(plan.id, NOW).dispatch;
  assert.equal(result.status, "stopped");
  assert.match(result.reason ?? "", /desktop control is not connected yet/);
  assert.deepEqual(calls.helper, []);
  const used = db.prepare("SELECT COALESCE(SUM(requests), 0) AS n FROM usage_event WHERE idem_key = ?").get(`${plan.id}:s1`) as { n: number };
  assert.equal(used.n, 0);
});

test("lastRun with a LocalOffer survives creating a fresh PlanService on the same DB", async () => {
  const oneStep = JSON.stringify({
    steps: [{ id: "s1", title: "Summarize this", kind: "research", dependsOn: [] }],
  });
  const { db, runners } = setup(oneStep);
  const failingRunners: StepRunners = {
    ...runners,
    helper: async () => {
      throw new Error("429 Too Many Requests, quota exceeded");
    },
  };
  const service1 = new PlanService({
    db,
    plannerModel: () => async () => oneStep,
    readyProviders: () => new Set(["agy", "copilot"]),
    runners: failingRunners,
  });
  const plan = await service1.create(input(), NOW);
  const result = await service1.approve(plan.id, NOW).dispatch;
  assert.equal(result.status, "stopped");
  assert.ok(result.offer, "expected a LocalOffer on limit stop");

  const service2 = new PlanService({
    db,
    plannerModel: () => async () => oneStep,
    readyProviders: () => new Set(["agy", "copilot"]),
    runners,
  });
  const viewed = service2.view(plan.id);
  assert.ok(viewed !== null);
  assert.deepEqual(viewed.lastRun, result);
  db.close();
});

// Lifecycle tests for the three plan gaps:
// 1. Cancelling a running plan aborts in-flight work, marks it rejected, and drops unused holds.
// 2. Re-routing on needs-reapproval updates steps and holds and returns the plan to proposed.
// 3. Session-to-plan link persists in SQLite across PlanService restarts.
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import type { RoutedPlan, RoutedStep, Units } from "@faraday/protocol";
import { LedgerStore } from "../packages/kernel/src/ledger/ledgerStore.ts";
import { migrateLedger } from "../packages/kernel/src/ledger/schema.ts";
import { seedRoutingConfig } from "../packages/kernel/src/ledger/seed.ts";
import { dispatchPlan, type StepOutcome } from "../packages/kernel/src/planner/dispatchPlan.ts";
import { PlanService, type StepRunners } from "../packages/kernel/src/planner/planService.ts";
import { PlanStore } from "../packages/kernel/src/planner/planStore.ts";

const NOW = "2026-12-20T12:00:00.000Z";
const RESET = "2026-12-20T14:00:00.000Z";
const UNITS: Units = { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 };
const TWO_STEPS = JSON.stringify({
  steps: [
    { id: "s1", title: "Summarize this", kind: "research", dependsOn: [] },
    { id: "s2", title: "Build a function", kind: "build", dependsOn: ["s1"] },
  ],
});

function makeStep(id: string, dependsOn: string[] = [], provider = "gemini"): RoutedStep {
  return {
    id,
    title: `Step ${id}`,
    kind: "research",
    dependsOn,
    provider,
    model: "m1",
    reason: "best fit for research",
    estimate: "1 requests, about 60s",
    reservedUnits: { ...UNITS },
  };
}

function holds(db: DatabaseSync, planId: string): number {
  return (db.prepare("SELECT COUNT(*) AS n FROM reservation WHERE run_id = ?").get(planId) as { n: number }).n;
}

function makeService(db: DatabaseSync, runners: Partial<StepRunners> = {}, ready = ["agy", "copilot"]) {
  migrateLedger(db);
  seedRoutingConfig(db, NOW);
  const base: StepRunners = {
    helper: async (_id, _mode, ctx) => `${ctx.step.id} done`,
    local: async (ctx) => `${ctx.step.id} done locally`,
    beginRun: () => "run_test",
    endRun: () => undefined,
    autonomyStopped: () => false,
  };
  return new PlanService({
    db,
    plannerModel: () => async () => TWO_STEPS,
    readyProviders: () => new Set(ready),
    runners: { ...base, ...runners },
  });
}

test("cancelling a running dispatch aborts in-flight work, marks rejected, and releases holds", async () => {
  const db = new DatabaseSync(":memory:");
  const store = new PlanStore(db);
  const ledger = new LedgerStore(db);
  db.prepare("INSERT INTO pool (id, label, kind, enabled, owner_reserve) VALUES ('p-free', 'free', 'free', 1, 0)").run();
  const p: RoutedPlan = {
    id: "p-cancel",
    task: "Cancel me",
    private: false,
    origin: "owner",
    steps: [makeStep("a"), makeStep("b", ["a"])],
    state: "proposed",
  };
  store.save(p);
  store.approve(p.id, AT_NOW);
  ledger.reserve({ runId: p.id, stepId: "a", poolId: "p-free", units: UNITS, expiresAt: RESET });
  ledger.reserve({ runId: p.id, stepId: "b", poolId: "p-free", units: UNITS, expiresAt: RESET });

  const ac = new AbortController();
  let sawAbort = false;
  let startedB = false;
  const run = dispatchPlan(
    p.id,
    {
      store,
      ledger,
      recheck: (s) => s.provider,
      signal: ac.signal,
      runStep: (step, signal) =>
        new Promise<StepOutcome>((resolve) => {
          if (step.id === "b") startedB = true;
          signal?.addEventListener("abort", () => {
            sawAbort = true;
          });
          setImmediate(() => ac.abort());
          // Intentionally never resolve step "a" to prove abort does not hang.
          void resolve;
        }),
    },
    AT_NOW,
  );
  const result = await run;
  assert.equal(result.status, "stopped");
  assert.match(result.reason ?? "", /cancelled/i);
  assert.equal(sawAbort, true);
  assert.equal(startedB, false);
  assert.equal(store.get(p.id)?.state, "rejected");
  assert.equal(holds(db, p.id), 0);
  db.close();
});

const AT_NOW = NOW;

test("PlanService.cancel stops a running plan and rejects further cancel/approve calls", async () => {
  const db = new DatabaseSync(":memory:");
  let releaseStep: (() => void) | undefined;
  const started: string[] = [];
  const service = makeService(db, {
    helper: async (_id, _mode, ctx) => {
      started.push(ctx.step.id);
      if (ctx.step.id === "s1") {
        await new Promise<void>((r) => {
          releaseStep = r;
        });
      }
      return "done";
    },
  });

  const plan = await service.create({ task: "cancel test", sessionId: "ses_1", chatPrivate: false, origin: "owner" }, NOW);
  const { dispatch } = service.approve(plan.id, NOW);
  await new Promise((r) => setImmediate(r));
  assert.equal(service.view(plan.id)?.plan.state, "running");

  const cancelled = service.cancel(plan.id);
  assert.equal(cancelled.state, "rejected");
  assert.equal(holds(db, plan.id), 0);

  releaseStep?.();
  const result = await dispatch;
  assert.equal(result.status, "stopped");
  assert.match(result.reason ?? "", /cancelled/i);
  assert.equal(service.view(plan.id)?.plan.state, "rejected");
  assert.deepEqual(started, ["s1"], "dependent step must not start after cancel");
  assert.throws(() => service.approve(plan.id, NOW), /rejected/);
  assert.throws(() => service.cancel(plan.id), /rejected/);
  db.close();
});

test("needs-reapproval re-routes steps to updated providers and lets owner re-approve", async () => {
  const db = new DatabaseSync(":memory:");
  const ran: string[] = [];
  const service = makeService(db, {
    helper: async (id, _mode, ctx) => {
      ran.push(`${ctx.step.id}@${id}`);
      return "ok";
    },
  });
  const ledger = new LedgerStore(db);

  const plan = await service.create({ task: "reroute test", sessionId: "ses_1", chatPrivate: false, origin: "owner" }, NOW);
  const firstProvider = plan.steps[0].provider;
  const poolId = (db.prepare("SELECT pool_id FROM pool_member WHERE provider = ?").get(firstProvider) as { pool_id: string }).pool_id;
  db.prepare(
    `INSERT INTO pool_window (id, pool_id, name, unit, limit_value, limit_source, anchor_kind, length_ms)
     VALUES ('cap-1', ?, 'cap 1', 'requests', 3, 'manual', 'fixed', NULL)`,
  ).run(poolId);
  ledger.openWindowInstance("cap-1", "2026-12-20T00:00:00.000Z", "2026-12-21T00:00:00.000Z");
  ledger.recordUsage({
    idemKey: "drain-cap",
    at: NOW,
    provider: firstProvider,
    model: "*",
    stepKind: "chat",
    source: "manual",
    requests: 5,
    tokensIn: 0,
    tokensOut: 0,
    usd: 0,
  });

  const firstAttempt = await service.approve(plan.id, NOW).dispatch;
  assert.equal(firstAttempt.status, "needs-reapproval");
  assert.deepEqual(ran, []);

  const updated = service.view(plan.id)?.plan;
  assert.equal(updated?.state, "proposed");
  assert.notEqual(updated?.steps[0].provider, firstProvider, "affected step must show its updated provider");

  // Re-approving with the updated choices now runs cleanly without looping.
  const secondAttempt = await service.approve(plan.id, NOW).dispatch;
  assert.equal(secondAttempt.status, "ran");
  assert.ok(ran.length >= 2);
  db.close();
});

test("session-to-plan link survives a PlanService restart on the same SQLite database", async () => {
  const db = new DatabaseSync(":memory:");
  const first = makeService(db);
  const created = await first.create({ task: "persist session", sessionId: "ses_persist", chatPrivate: false, origin: "owner" }, NOW);

  // Simulate daemon restart: brand-new PlanService instance backed by the same DB.
  const seenSessions: string[] = [];
  const restarted = makeService(db, {
    beginRun: (_plan, sessionId) => {
      seenSessions.push(sessionId);
      return "run_after_restart";
    },
  });

  assert.equal(restarted.view(created.id)?.plan.id, created.id);
  const res = await restarted.approve(created.id, NOW).dispatch;
  assert.equal(res.status, "ran");
  assert.deepEqual(seenSessions, ["ses_persist"]);
  assert.equal(restarted.view(created.id)?.plan.state, "done");
  db.close();
});

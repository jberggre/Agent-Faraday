// Helper plan steps that hit a usage limit teach the ledger the reset time. Fake runners, pinned clock.
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import type { RoutedPlan, RoutedStep } from "@faraday/protocol";
import { migrateLedger } from "../packages/kernel/src/ledger/schema.ts";
import { seedRoutingConfig } from "../packages/kernel/src/ledger/seed.ts";
import { PlanService, type StepRunners } from "../packages/kernel/src/planner/planService.ts";
import { makeRunStep } from "../packages/kernel/src/planner/planRunStep.ts";

const NOW = "2026-12-20T12:00:00.000Z";

function routed(over: Partial<RoutedStep> = {}): RoutedStep {
  return {
    id: "s1", title: "Step", kind: "research", dependsOn: [], provider: "copilot", model: "*",
    reason: "r", estimate: "e", reservedUnits: { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 }, ...over,
  };
}

const planOf = (steps: RoutedStep[]): RoutedPlan => ({ id: "p", task: "t", private: false, origin: "owner", steps, state: "running" });

function runners(helperError?: string): StepRunners {
  return {
    helper: async () => {
      if (helperError) throw new Error(helperError);
      return "done";
    },
    local: async () => "local",
    beginRun: () => "run_1",
    endRun: () => undefined,
    autonomyStopped: () => false,
  };
}

test("a limit failure calls onLimit with the provider, model and parsed reset; other outcomes do not", async () => {
  const seen: Array<[string, string, string | undefined]> = [];
  const make = (err?: string) => makeRunStep({
    plan: planOf([routed()]), sessionId: "ses", runId: "run_1", runners: runners(err), ready: new Set(["copilot"]), now: NOW,
    onLimit: (step, resetAt) => { seen.push([step.provider, step.model, resetAt]); },
  });
  const out = await make("usage limit reached, try again in 2h")(routed());
  assert.equal(out.kind, "limit");
  assert.deepEqual(seen, [["copilot", "*", "2026-12-20T14:00:00.000Z"]]);
  await make("disk full")(routed());
  await make()(routed());
  assert.equal(seen.length, 1);
});

test("an onLimit that throws does not change the outcome", async () => {
  const runStep = makeRunStep({
    plan: planOf([routed()]), sessionId: "ses", runId: "run_1", runners: runners("429 Too Many Requests"), ready: new Set(["copilot"]), now: NOW,
    onLimit: () => { throw new Error("ledger closed"); },
  });
  const out = await runStep(routed());
  assert.equal(out.kind, "limit");
});

test("PlanService with learnLimits marks the pool full until the reset, once, without a second event", async () => {
  const db = new DatabaseSync(":memory:");
  migrateLedger(db);
  seedRoutingConfig(db, NOW);
  const reply = JSON.stringify({ steps: [{ id: "s1", title: "Summarize this", kind: "research", dependsOn: [] }] });
  const service = new PlanService({
    db,
    plannerModel: () => async () => reply,
    readyProviders: () => new Set(["copilot"]),
    runners: runners("usage limit reached, try again in 2h"),
    learnLimits: true,
  });
  const plan = await service.create({ task: "summarize this", sessionId: "ses", chatPrivate: false, origin: "owner" }, NOW);
  const helperSteps = plan.steps.filter((s) => s.provider === "copilot");
  assert.ok(helperSteps.length > 0, "a step is routed to copilot");
  const result = await service.approve(plan.id, NOW).dispatch;
  assert.equal(result.status, "stopped");
  const rows = db.prepare("SELECT source, remaining, reset_at FROM usage_correction").all() as Array<Record<string, unknown>>;
  assert.equal(rows.length, 1);
  assert.deepEqual({ ...rows[0] }, { source: "limit-error", remaining: 0, reset_at: "2026-12-20T14:00:00.000Z" });
  const limitEvents = db.prepare("SELECT COUNT(*) AS n FROM usage_event WHERE source = 'limit-error'").get() as { n: number };
  assert.equal(limitEvents.n, 1, "dispatchPlan's own limit-error event is the only one");
});

test("PlanService without learnLimits writes no correction", async () => {
  const db = new DatabaseSync(":memory:");
  migrateLedger(db);
  seedRoutingConfig(db, NOW);
  const reply = JSON.stringify({ steps: [{ id: "s1", title: "Summarize this", kind: "research", dependsOn: [] }] });
  const service = new PlanService({
    db, plannerModel: () => async () => reply, readyProviders: () => new Set(["copilot"]),
    runners: runners("usage limit reached, try again in 2h"),
  });
  const plan = await service.create({ task: "summarize this", sessionId: "ses", chatPrivate: false, origin: "owner" }, NOW);
  await service.approve(plan.id, NOW).dispatch;
  assert.equal((db.prepare("SELECT COUNT(*) AS n FROM usage_correction").get() as { n: number }).n, 0);
});

import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import type { RoutedPlan, RoutedStep, Units } from "@faraday/protocol";
import { LedgerStore } from "../packages/kernel/src/ledger/ledgerStore.ts";
import { PlanStore } from "../packages/kernel/src/planner/planStore.ts";
import {
  dispatchPlan,
  type DispatchDeps,
  type StepOutcome,
} from "../packages/kernel/src/planner/dispatchPlan.ts";

const AT = "2026-12-20T12:00:00.000Z";
const RESET = "2026-12-20T14:00:00.000Z";
const UNITS: Units = { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 };
const DONE: StepOutcome = { ok: true, kind: "done" };

function step(id: string, dependsOn: string[] = [], provider = "gemini"): RoutedStep {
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

function proposed(id: string, steps: RoutedStep[]): RoutedPlan {
  return { id, task: "Summarise the notes", private: false, origin: "owner", steps, state: "proposed" };
}

type Harness = {
  db: DatabaseSync;
  store: PlanStore;
  ledger: LedgerStore;
  started: string[];
  deps: (over?: Partial<DispatchDeps>) => DispatchDeps;
};

/** A store and ledger on one in-memory database, with a fake runStep that records each start. */
function harness(outcomes: Record<string, StepOutcome> = {}): Harness {
  const db = new DatabaseSync(":memory:");
  const store = new PlanStore(db);
  const ledger = new LedgerStore(db);
  const started: string[] = [];
  const h: Harness = {
    db,
    store,
    ledger,
    started,
    deps: (over = {}) => ({
      store,
      ledger,
      runStep: async (s: RoutedStep) => {
        started.push(s.id);
        return outcomes[s.id] ?? DONE;
      },
      recheck: (s: RoutedStep) => s.provider,
      ...over,
    }),
  };
  return h;
}

function approvedPlan(h: Harness, p: RoutedPlan): void {
  h.store.save(p);
  h.store.approve(p.id, AT);
}

function reservationsFor(h: Harness, runId: string): number {
  const row = h.db.prepare("SELECT COUNT(*) AS n FROM reservation WHERE run_id = ?").get(runId) as { n: number };
  return Number(row.n);
}

function usageKeys(h: Harness): string[] {
  const rows = h.db.prepare("SELECT idem_key FROM usage_event ORDER BY id").all() as Array<{ idem_key: string }>;
  return rows.map((r) => r.idem_key);
}

function addPool(h: Harness): void {
  h.db.prepare("INSERT INTO pool (id, label, kind, enabled, owner_reserve) VALUES ('p-free', 'free', 'free', 1, 0)").run();
}

function reserve(h: Harness, runId: string, stepId: string): void {
  h.ledger.reserve({ runId, stepId, poolId: "p-free", units: UNITS, expiresAt: RESET });
}

test("an unapproved plan never runs", async () => {
  const h = harness();
  h.store.save(proposed("p1", [step("a")]));
  const result = await dispatchPlan("p1", h.deps(), AT);
  assert.equal(result.status, "stopped");
  assert.deepEqual(h.started, []);
  assert.equal(h.store.get("p1")?.state, "proposed");
  h.db.close();
});

test("an unknown plan stops without running anything", async () => {
  const h = harness();
  const result = await dispatchPlan("nope", h.deps(), AT);
  assert.equal(result.status, "stopped");
  assert.deepEqual(h.started, []);
  h.db.close();
});

test("a changed router choice at dispatch returns needs-reapproval and runs nothing", async () => {
  const h = harness();
  approvedPlan(h, proposed("p1", [step("a"), step("b", ["a"])]));
  const result = await dispatchPlan("p1", h.deps({
    recheck: (s) => (s.id === "b" ? "claude" : s.provider),
  }), AT);
  assert.equal(result.status, "needs-reapproval");
  assert.match(result.reason ?? "", /b/);
  assert.deepEqual(h.started, []);
  assert.equal(h.store.get("p1")?.state, "proposed");
  assert.equal(h.store.get("p1")?.steps.find((s) => s.id === "b")?.provider, "claude");
  h.db.close();
});

test("a recheck that now finds no provider counts as local and differs from a provider step", async () => {
  const h = harness();
  approvedPlan(h, proposed("p1", [step("a")]));
  const result = await dispatchPlan("p1", h.deps({ recheck: () => null }), AT);
  assert.equal(result.status, "needs-reapproval");
  assert.deepEqual(h.started, []);
  h.db.close();
});

test("a limit outcome stops the plan, yields the local offer, and starts no other provider", async () => {
  const h = harness({ a: { ok: false, kind: "limit", resetAt: RESET } });
  approvedPlan(h, proposed("p1", [step("a"), step("b", ["a"], "claude")]));
  const result = await dispatchPlan("p1", h.deps(), AT);
  assert.equal(result.status, "stopped");
  assert.deepEqual(h.started, ["a"]);
  assert.equal(result.offer?.title, "gemini is out of usage. Run locally?");
  assert.deepEqual(result.offer?.actions, ["Run locally", "Wait", "Cancel"]);
  assert.equal(h.store.get("p1")?.state, "failed");
  h.db.close();
});

test("a refusal stops the plan and yields the declined offer", async () => {
  const h = harness({ a: { ok: false, kind: "refusal" } });
  approvedPlan(h, proposed("p1", [step("a"), step("b", ["a"])]));
  const result = await dispatchPlan("p1", h.deps(), AT);
  assert.equal(result.status, "stopped");
  assert.deepEqual(h.started, ["a"]);
  assert.equal(result.offer?.title, "Cloud declined. Run locally?");
  h.db.close();
});

test("an error outcome stops the plan without an offer", async () => {
  const h = harness({ a: { ok: false, kind: "error" } });
  approvedPlan(h, proposed("p1", [step("a"), step("b", ["a"])]));
  const result = await dispatchPlan("p1", h.deps(), AT);
  assert.equal(result.status, "stopped");
  assert.equal(result.offer, undefined);
  assert.deepEqual(h.started, ["a"]);
  h.db.close();
});

test("a runStep that throws is an error outcome and stops the plan", async () => {
  const h = harness();
  approvedPlan(h, proposed("p1", [step("a"), step("b", ["a"])]));
  const result = await dispatchPlan("p1", h.deps({
    runStep: async () => {
      throw new Error("boom");
    },
  }), AT);
  assert.equal(result.status, "stopped");
  assert.equal(h.store.get("p1")?.state, "failed");
  h.db.close();
});

test("steps run in dependency order", async () => {
  const h = harness();
  approvedPlan(h, proposed("p1", [step("c", ["b"]), step("b", ["a"]), step("a")]));
  const result = await dispatchPlan("p1", h.deps(), AT);
  assert.equal(result.status, "ran");
  assert.deepEqual(h.started, ["a", "b", "c"]);
  assert.equal(h.store.get("p1")?.state, "done");
  h.db.close();
});

test("independent steps start together", async () => {
  const h = harness();
  const gates = new Map<string, () => void>();
  const startedTogether: string[] = [];
  approvedPlan(h, proposed("p1", [step("a"), step("b"), step("c", ["a", "b"])]));
  const running = dispatchPlan("p1", h.deps({
    runStep: (s) =>
      new Promise<StepOutcome>((resolve) => {
        startedTogether.push(s.id);
        gates.set(s.id, () => resolve(DONE));
      }),
  }), AT);
  // Both independent steps must be in flight before either finishes.
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(startedTogether.sort(), ["a", "b"]);
  gates.get("a")?.();
  gates.get("b")?.();
  await new Promise((r) => setImmediate(r));
  gates.get("c")?.();
  const result = await running;
  assert.equal(result.status, "ran");
  h.db.close();
});

test("a finished step records usage under the key runId:stepId", async () => {
  const h = harness();
  approvedPlan(h, proposed("p1", [step("a")]));
  await dispatchPlan("p1", h.deps(), AT);
  assert.deepEqual(usageKeys(h), ["p1:a"]);
  h.db.close();
});

test("the actual units replace the estimate when the outcome reports them", async () => {
  const h = harness({ a: { ok: true, kind: "done", actual: { requests: 3, tokensIn: 10, tokensOut: 5, usd: 0 } } });
  addPool(h);
  approvedPlan(h, proposed("p1", [step("a")]));
  reserve(h, "p1", "a");
  await dispatchPlan("p1", h.deps(), AT);
  const row = h.db.prepare("SELECT requests, tokens_in AS tokensIn FROM usage_event WHERE idem_key = 'p1:a'")
    .get() as { requests: number; tokensIn: number };
  assert.equal(row.requests, 3);
  assert.equal(row.tokensIn, 10);
  h.db.close();
});

test("a reservation is released when its step finishes", async () => {
  const h = harness();
  addPool(h);
  approvedPlan(h, proposed("p1", [step("a")]));
  reserve(h, "p1", "a");
  assert.equal(reservationsFor(h, "p1"), 1);
  await dispatchPlan("p1", h.deps(), AT);
  assert.equal(reservationsFor(h, "p1"), 0);
  h.db.close();
});

test("reservations of steps that never ran are released when the plan stops", async () => {
  const h = harness({ a: { ok: false, kind: "limit", resetAt: RESET } });
  addPool(h);
  approvedPlan(h, proposed("p1", [step("a"), step("b", ["a"])]));
  reserve(h, "p1", "a");
  reserve(h, "p1", "b");
  await dispatchPlan("p1", h.deps(), AT);
  assert.equal(reservationsFor(h, "p1"), 0);
  h.db.close();
});

test("a local step runs without writing usage for a provider", async () => {
  const h = harness();
  approvedPlan(h, proposed("p1", [step("a", [], "local")]));
  const result = await dispatchPlan("p1", h.deps({ recheck: () => "local" }), AT);
  assert.equal(result.status, "ran");
  assert.deepEqual(usageKeys(h), []);
  h.db.close();
});

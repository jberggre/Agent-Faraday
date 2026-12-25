import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import type { PlanStep, RoutingPlan, StepKind } from "@faraday/protocol";
import { LedgerStore } from "../packages/kernel/src/ledger/ledgerStore.ts";
import { DEFAULT_SCORE_CONFIG } from "../packages/kernel/src/ledger/score.ts";
import type { RoutingConfig } from "../packages/kernel/src/ledger/routingConfigTypes.ts";
import type { Candidate } from "../packages/kernel/src/ledger/route.ts";
import { routePlan, type RoutePlanDeps } from "../packages/kernel/src/planner/routePlan.ts";

const NOW = "2026-12-20T12:00:00.000Z";
const START = "2026-12-17T02:00:00.000Z";
const RESET = "2026-12-24T02:00:00.000Z";
// A short-lived window: resets an hour after NOW, so it paces as nearly used up.
const SOON = "2026-12-20T13:00:00.000Z";
const ONE = { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 };

function freshLedger(): { db: DatabaseSync; ledger: LedgerStore } {
  const db = new DatabaseSync(":memory:");
  return { db, ledger: new LedgerStore(db) };
}

/** One pool with one fixed weekly-style window for a provider (model m1). */
function addPool(
  db: DatabaseSync,
  ledger: LedgerStore,
  spec: { id: string; provider: string; kind: "free" | "subscription"; limit: number; used: number; resetAt: string },
): void {
  db.prepare("INSERT INTO pool (id, label, kind, enabled, owner_reserve) VALUES (?, ?, ?, 1, 0)")
    .run(spec.id, spec.id, spec.kind);
  db.prepare("INSERT INTO pool_member (pool_id, provider, model) VALUES (?, ?, 'm1')")
    .run(spec.id, spec.provider);
  const winId = `${spec.id}:window`;
  db.prepare(
    `INSERT INTO pool_window (id, pool_id, name, unit, limit_value, limit_source, anchor_kind, length_ms)
     VALUES (?, ?, 'window', 'requests', ?, 'published', 'fixed', NULL)`,
  ).run(winId, spec.id, spec.limit);
  ledger.openWindowInstance(winId, START, spec.resetAt);
  if (spec.used > 0) {
    ledger.recordUsage({
      idemKey: `seed-${spec.id}`,
      at: NOW,
      provider: spec.provider,
      model: "m1",
      stepKind: "chat",
      source: "faraday",
      requests: spec.used,
      tokensIn: 0,
      tokensOut: 0,
      usd: 0,
    });
  }
}

function cfg(fits: Record<string, number>): RoutingConfig {
  return { fit: (_kind: StepKind, id: string) => fits[id] ?? 0, floor: () => 0.2, score: DEFAULT_SCORE_CONFIG };
}

function providers(ids: string[]): Candidate[] {
  return ids.map((providerId) => ({ providerId, model: "m1", automatable: true, pools: [] }));
}

function step(id: string, kind: StepKind, dependsOn: string[] = []): PlanStep {
  return { id, title: `${id} title`, kind, dependsOn };
}

function plan(steps: PlanStep[], isPrivate = false): RoutingPlan {
  return { id: "plan-1", task: "test task", private: isPrivate, origin: "owner", steps };
}

function deps(
  ledger: LedgerStore,
  candidates: Candidate[],
  fits: Record<string, number>,
  requests = 1,
): RoutePlanDeps {
  return {
    ledger,
    cfg: cfg(fits),
    candidates: () => candidates.map((c) => ({ ...c })),
    estimate: () => ({ estUnits: { ...ONE, requests }, estDurationMs: 60_000 }),
  };
}

test("two parallel steps do not both pick the same nearly-empty pool", () => {
  const { db, ledger } = freshLedger();
  // Pool a has 3 requests of headroom: enough for one 2-request step, not for two.
  addPool(db, ledger, { id: "tight", provider: "a", kind: "free", limit: 10, used: 7, resetAt: SOON });
  addPool(db, ledger, { id: "wide", provider: "b", kind: "subscription", limit: 100, used: 0, resetAt: RESET });

  const routed = routePlan(
    plan([step("s1", "research"), step("s2", "research")]),
    deps(ledger, providers(["a", "b"]), { a: 0.9, b: 0.6 }, 2),
    NOW,
  );

  assert.equal(routed.steps[0].provider, "a");
  assert.equal(routed.steps[1].provider, "b");
  db.close();
});

test("a private plan routes every step local and drops the verify step", () => {
  const { db, ledger } = freshLedger();
  addPool(db, ledger, { id: "wide", provider: "a", kind: "subscription", limit: 100, used: 0, resetAt: RESET });

  const routed = routePlan(
    plan([step("s1", "research"), step("s2", "build", ["s1"])], true),
    deps(ledger, providers(["a"]), { a: 0.9 }),
    NOW,
  );

  assert.equal(routed.steps.length, 2);
  assert.ok(routed.steps.every((s) => s.provider === "local"));
  assert.ok(routed.droppedVerify);
  db.close();
});

test("a build step adds a review step with a different provider", () => {
  const { db, ledger } = freshLedger();
  addPool(db, ledger, { id: "pa", provider: "a", kind: "subscription", limit: 100, used: 0, resetAt: RESET });
  addPool(db, ledger, { id: "pb", provider: "b", kind: "subscription", limit: 100, used: 0, resetAt: RESET });

  const routed = routePlan(
    plan([step("s1", "build")]),
    deps(ledger, providers(["a", "b"]), { a: 0.9, b: 0.8 }),
    NOW,
  );

  assert.equal(routed.steps.length, 2);
  assert.equal(routed.steps[0].provider, "a");
  const verify = routed.steps[1];
  assert.equal(verify.kind, "review");
  assert.deepEqual(verify.dependsOn, ["s1"]);
  assert.equal(verify.provider, "b");
  assert.equal(routed.droppedVerify, undefined);
  db.close();
});

test("with one provider above the fit floor, droppedVerify is set and no verify step is added", () => {
  const { db, ledger } = freshLedger();
  addPool(db, ledger, { id: "pa", provider: "a", kind: "subscription", limit: 100, used: 0, resetAt: RESET });
  addPool(db, ledger, { id: "pb", provider: "b", kind: "subscription", limit: 100, used: 0, resetAt: RESET });

  const routed = routePlan(
    plan([step("s1", "build")]),
    // b is below the 0.2 floor for every kind, so it cannot take a review.
    deps(ledger, providers(["a", "b"]), { a: 0.9, b: 0.1 }),
    NOW,
  );

  assert.equal(routed.steps.length, 1);
  assert.equal(routed.steps[0].kind, "build");
  assert.ok(routed.droppedVerify);
  db.close();
});

test("generated verify step ID avoids colliding with an existing step ID", () => {
  const { db, ledger } = freshLedger();
  addPool(db, ledger, { id: "pa", provider: "a", kind: "subscription", limit: 100, used: 0, resetAt: RESET });
  addPool(db, ledger, { id: "pb", provider: "b", kind: "subscription", limit: 100, used: 0, resetAt: RESET });

  const routed = routePlan(
    plan([step("s1", "build"), step("s1-verify", "research")]),
    deps(ledger, providers(["a", "b"]), { a: 0.9, b: 0.8 }),
    NOW,
  );

  const ids = routed.steps.map((s) => s.id);
  assert.equal(new Set(ids).size, ids.length, "all step IDs must be unique");
  assert.ok(ids.includes("s1-verify"));
  assert.ok(ids.includes("s1-verify-2"));
  db.close();
});

test("steps are routed after their dependencies", () => {
  const { db, ledger } = freshLedger();
  addPool(db, ledger, { id: "pa", provider: "a", kind: "subscription", limit: 100, used: 0, resetAt: RESET });

  const routed = routePlan(
    plan([step("s2", "research", ["s1"]), step("s1", "research")]),
    deps(ledger, providers(["a"]), { a: 0.9 }),
    NOW,
  );

  assert.deepEqual(routed.steps.map((s) => s.id), ["s1", "s2"]);
  db.close();
});

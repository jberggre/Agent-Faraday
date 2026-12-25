// Routes a validated plan step by step, in dependency order. Each routed step reserves its
// estimate in the pools it draws on, so the next step sees the lower headroom.
// Times are ISO string arguments; nothing here reads the system clock.
import type { PlanStep, RoutedPlan, RoutedStep, RoutingPlan, StepKind, Units } from "@faraday/protocol";
import { route, type Candidate, type RouteStep } from "../ledger/route.ts";
import type { LedgerStore } from "../ledger/ledgerStore.ts";
import type { RoutingConfig } from "../ledger/routingConfigTypes.ts";

export type RoutePlanDeps = {
  ledger: LedgerStore;
  cfg: RoutingConfig;
  /**
   * Provider and model pairs to consider. The `pools` field is ignored: pools are read
   * from the ledger before every step, so each step sees the reservations made before it.
   */
  candidates: () => Candidate[];
  estimate: (kind: StepKind) => Pick<RouteStep, "estUnits" | "estDurationMs">;
};

type Placement = {
  provider: string;
  model: string;
  reason: string;
  estimate: string;
  reservedUnits: Units;
  local: boolean;
};

const ZERO_UNITS: Units = { requests: 0, tokensIn: 0, tokensOut: 0, usd: 0 };
const LOCAL = "local";
const MAX_TITLE_LENGTH = 120;

/** Dependency order, keeping the plan's own order where the dependencies allow. */
function orderSteps(steps: PlanStep[]): PlanStep[] {
  const done = new Set<string>();
  const left = [...steps];
  const out: PlanStep[] = [];
  while (left.length > 0) {
    const index = left.findIndex((s) => s.dependsOn.every((dep) => done.has(dep)));
    if (index === -1) throw new Error("plan steps depend on each other in a loop");
    const [next] = left.splice(index, 1);
    done.add(next.id);
    out.push(next);
  }
  return out;
}

/** Candidates with their pools read from the ledger at `now`, reservations included. */
function liveCandidates(deps: RoutePlanDeps, now: string): Candidate[] {
  return deps.candidates().map((c) => ({
    ...c,
    pools: deps.ledger.windowsFor(c.providerId, c.model, now).map((p) => ({ kind: p.kind, windows: p.windows })),
  }));
}

/** Routes one step among the given candidates and, when a provider is chosen, reserves its estimate. */
function place(
  deps: RoutePlanDeps,
  plan: RoutingPlan,
  stepId: string,
  kind: StepKind,
  candidates: Candidate[],
  now: string,
): Placement {
  const est = deps.estimate(kind);
  const estimate = `${est.estUnits.requests} requests, about ${Math.max(1, Math.round(est.estDurationMs / 1000))}s`;
  const result = route(
    { kind, private: plan.private, estUnits: est.estUnits, estDurationMs: est.estDurationMs },
    candidates,
    deps.cfg,
    now,
  );
  if (!("model" in result)) {
    return { provider: LOCAL, model: LOCAL, reason: result.reason, estimate, reservedUnits: { ...ZERO_UNITS }, local: true };
  }
  const expiresAt = new Date(Date.parse(now) + est.estDurationMs).toISOString();
  for (const pool of deps.ledger.windowsFor(result.choice, result.model, now)) {
    deps.ledger.reserve({ runId: plan.id, stepId, poolId: pool.poolId, units: est.estUnits, expiresAt });
  }
  return {
    provider: result.choice,
    model: result.model,
    reason: result.reason,
    estimate,
    reservedUnits: { ...est.estUnits },
    local: false,
  };
}

function withPlacement(step: PlanStep, placement: Placement): RoutedStep {
  return {
    ...step,
    provider: placement.provider,
    model: placement.model,
    reason: placement.reason,
    estimate: placement.estimate,
    reservedUnits: placement.reservedUnits,
  };
}

/**
 * Routes every step. A `build` step gets a `review` step by a different provider when one is
 * above the fit floor and has headroom; otherwise the plan records `droppedVerify`.
 */
export function routePlan(plan: RoutingPlan, deps: RoutePlanDeps, now: string): RoutedPlan {
  const routed: RoutedStep[] = [];
  const dropped: string[] = [];
  const usedIds = new Set(plan.steps.map((s) => s.id));

  for (const step of orderSteps(plan.steps)) {
    const main = place(deps, plan, step.id, step.kind, liveCandidates(deps, now), now);
    routed.push(withPlacement(step, main));
    if (step.kind !== "build") continue;

    if (main.local) {
      dropped.push(`${step.id}: no review, the build did not go to a provider (${main.reason})`);
      continue;
    }
    const others = liveCandidates(deps, now).filter((c) => c.providerId !== main.provider);
    let verifyId = `${step.id}-verify`;
    let suffix = 2;
    while (usedIds.has(verifyId)) {
      verifyId = `${step.id}-verify-${suffix++}`;
    }
    usedIds.add(verifyId);
    const verify = place(deps, plan, verifyId, "review", others, now);
    if (verify.local) {
      dropped.push(`${step.id}: no other provider above the fit floor could review it (${verify.reason})`);
      continue;
    }
    const verifyStep: PlanStep = {
      id: verifyId,
      title: `Review: ${step.title}`.slice(0, MAX_TITLE_LENGTH),
      kind: "review",
      dependsOn: [step.id],
    };
    routed.push(withPlacement(verifyStep, verify));
  }

  const out: RoutedPlan = {
    id: plan.id,
    task: plan.task,
    private: plan.private,
    origin: plan.origin,
    steps: routed,
    state: "proposed",
  };
  if (dropped.length > 0) out.droppedVerify = dropped.join("; ");
  return out;
}

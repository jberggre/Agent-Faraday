// Runs an approved plan. Nothing runs unless the stored plan is approved and every step's router
// choice still matches the approval; a changed choice sends the plan back to proposed.
// A limit or refusal stops the plan and returns the local-offer card data; no other provider starts.
// Times are ISO string arguments; nothing here reads the system clock.
import type { RoutedPlan, RoutedStep, Units } from "@faraday/protocol";
import type { LedgerStore, UsageEvent } from "../ledger/ledgerStore.ts";
import { buildLocalOffer, type LocalOffer } from "../localOffer.ts";
import type { ReplyVerdict } from "../refusalDetector.ts";
import type { PlanStore } from "./planStore.ts";

export type StepOutcome = {
  ok: boolean;
  kind: "done" | "limit" | "refusal" | "error";
  resetAt?: string;
  artifact?: string;
  /** Plain words on why the step ended as it did; part of the reason a stopped plan gives. */
  detail?: string;
  /** Real usage for the step. Without it the step's reserved estimate is recorded as its usage. */
  actual?: Units;
};

export type DispatchDeps = {
  store: PlanStore;
  ledger: LedgerStore;
  runStep: (step: RoutedStep, signal?: AbortSignal) => Promise<StepOutcome>;
  /** The provider the router would pick for this step now. `null` means no provider: local. */
  recheck: (step: RoutedStep) => string | null;
  /** Optional: re-routes all steps when pre-flight recheck detects a changed choice. */
  reroute?: (plan: RoutedPlan, now: string) => RoutedStep[];
  /** Optional: aborts a running dispatch, marking the plan rejected and releasing unused holds. */
  signal?: AbortSignal;
};

export type DispatchResult = {
  status: "ran" | "needs-reapproval" | "stopped";
  reason?: string;
  offer?: LocalOffer;
};

const LOCAL = "local";

type Failure = { step: RoutedStep; outcome: StepOutcome };

/** Local-offer card data for a limit or a refusal. Other outcomes carry no offer. */
function offerFor(failure: Failure, now: string): LocalOffer | undefined {
  const { step, outcome } = failure;
  let verdict: ReplyVerdict;
  if (outcome.kind === "limit") {
    verdict = {
      kind: "limit",
      reason: "usage limit reported",
      resetAt: outcome.resetAt === undefined ? null : Date.parse(outcome.resetAt),
    };
  } else if (outcome.kind === "refusal") {
    verdict = { kind: "refusal", reason: "declined" };
  } else {
    return undefined;
  }
  return buildLocalOffer(verdict, step.provider, Date.parse(now)) ?? undefined;
}

/** Runs one step. A thrown error is an error outcome, so the plan can stop cleanly. */
async function runOne(step: RoutedStep, deps: DispatchDeps): Promise<StepOutcome> {
  try {
    return await deps.runStep(step, deps.signal);
  } catch {
    return { ok: false, kind: "error" };
  }
}

/** Cancels the plan: drops holds on uncompleted steps, marks the plan rejected, and says why. */
function cancel(
  plan: RoutedPlan,
  unfinished: RoutedStep[],
  deps: DispatchDeps,
): DispatchResult {
  for (const s of unfinished) deps.ledger.release(plan.id, s.id);
  deps.store.setState(plan.id, "rejected");
  return { status: "stopped", reason: "cancelled by owner" };
}

/** Waits for a batch of step promises, or resolves to null as soon as `signal` aborts. */
function raceAbort<T>(work: Promise<T>, signal?: AbortSignal): Promise<T | null> {
  if (signal === undefined) return work;
  if (signal.aborted) {
    work.catch(() => undefined);
    return Promise.resolve(null);
  }
  return new Promise<T | null>((resolve) => {
    const onAbort = () => resolve(null);
    signal.addEventListener("abort", onAbort, { once: true });
    work.then(
      (value) => {
        signal.removeEventListener("abort", onAbort);
        resolve(value);
      },
      () => {
        signal.removeEventListener("abort", onAbort);
        resolve(null);
      },
    );
  });
}

/** Releases the step's holds. A step that ran also records its usage under `runId:stepId`. */
function finish(runId: string, step: RoutedStep, outcome: StepOutcome, now: string, ledger: LedgerStore): void {
  if (step.provider === LOCAL) {
    ledger.release(runId, step.id);
    return;
  }
  const units = outcome.actual ?? step.reservedUnits;
  const event: UsageEvent = {
    ...units,
    idemKey: `${runId}:${step.id}`,
    at: now,
    provider: step.provider,
    model: step.model,
    stepKind: step.kind,
    source: outcome.kind === "limit" ? "limit-error" : "faraday",
  };
  ledger.release(runId, step.id, event);
}

/** Ends the plan early: drops holds on steps that never ran, marks the plan failed, and says why. */
function stop(
  plan: RoutedPlan,
  unfinished: RoutedStep[],
  failure: Failure | undefined,
  now: string,
  deps: DispatchDeps,
  reason: string,
): DispatchResult {
  for (const s of unfinished) deps.ledger.release(plan.id, s.id);
  deps.store.setState(plan.id, "failed");
  const result: DispatchResult = { status: "stopped", reason };
  const offer = failure === undefined ? undefined : offerFor(failure, now);
  if (offer !== undefined) result.offer = offer;
  return result;
}

/**
 * Runs the approved plan in dependency order. Steps whose dependencies are done start together.
 * A failed step stops the plan: no later step starts, and no step moves to another provider.
 */
export async function dispatchPlan(planId: string, deps: DispatchDeps, now: string): Promise<DispatchResult> {
  const plan = deps.store.get(planId);
  if (plan === null) return { status: "stopped", reason: `no plan ${planId}` };
  if (plan.state !== "approved") {
    return { status: "stopped", reason: `plan is ${plan.state}; only an approved plan runs` };
  }

  if (deps.signal?.aborted) {
    return cancel(plan, plan.steps, deps);
  }

  let changedReason: string | undefined;
  const fallbackSteps: RoutedStep[] = [];
  for (const s of plan.steps) {
    const choice = deps.recheck(s) ?? LOCAL;
    if (choice !== s.provider) {
      if (changedReason === undefined) {
        changedReason = `${s.title}: approved for ${s.provider}, the router now picks ${choice}`;
      }
      fallbackSteps.push({
        ...s,
        provider: choice,
        model: choice === LOCAL ? LOCAL : s.model,
        reason: choice === LOCAL ? "no provider available; local fallback" : `router now picks ${choice}`,
      });
    } else {
      fallbackSteps.push(s);
    }
  }
  if (changedReason !== undefined) {
    const nextSteps = deps.reroute ? deps.reroute(plan, now) : fallbackSteps;
    deps.store.replaceSteps(planId, nextSteps, "proposed");
    return { status: "needs-reapproval", reason: changedReason };
  }

  deps.store.setState(planId, "running");
  const done = new Set<string>();
  let waiting = [...plan.steps];
  while (waiting.length > 0) {
    if (deps.signal?.aborted) {
      return cancel(plan, waiting, deps);
    }
    const ready = waiting.filter((s) => s.dependsOn.every((d) => done.has(d)));
    if (ready.length === 0) {
      return stop(plan, waiting, undefined, now, deps, "plan steps depend on each other in a loop");
    }
    waiting = waiting.filter((s) => !ready.includes(s));

    const settled = new Map<string, StepOutcome>();
    const batch = Promise.all(
      ready.map(async (s) => {
        const outcome = await runOne(s, deps);
        settled.set(s.id, outcome);
        return { step: s, outcome };
      }),
    );
    const results = await raceAbort(batch, deps.signal);
    if (results === null || deps.signal?.aborted) {
      const unfinished: RoutedStep[] = [...waiting];
      for (const s of ready) {
        const outcome = settled.get(s.id);
        if (outcome !== undefined) finish(plan.id, s, outcome, now, deps.ledger);
        else unfinished.push(s);
      }
      return cancel(plan, unfinished, deps);
    }

    let failure: Failure | undefined;
    for (const { step, outcome } of results) {
      finish(plan.id, step, outcome, now, deps.ledger);
      if (outcome.ok) {
        done.add(step.id);
      } else if (failure === undefined) {
        failure = { step, outcome };
      }
    }
    if (failure !== undefined) {
      return stop(plan, waiting, failure, now, deps, `${failure.step.title} ended with ${failure.outcome.kind}${failure.outcome.detail ? `: ${failure.outcome.detail}` : ""}`);
    }
  }

  deps.store.setState(planId, "done");
  return { status: "ran" };
}

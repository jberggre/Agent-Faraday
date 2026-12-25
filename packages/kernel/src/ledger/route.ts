// Best-fit router: picks the provider whose binding window is most worth spending.
// Pure: every decision takes `now` as an ISO string; nothing reads the system clock.
import type { StepKind, Units } from "@faraday/protocol";
import { nextReset, remainingFraction } from "./windowMath.ts";
import { score, urgency, type WindowState } from "./score.ts";
import type { PoolKind, RoutingConfig } from "./routingConfigTypes.ts";

export type RouteStep = { kind: StepKind; private: boolean; estUnits: Units; estDurationMs: number };

export type Candidate = {
  providerId: string;
  model: string;
  automatable: boolean;
  pools: Array<{ kind: PoolKind; windows: WindowState[] }>;
};

export type RouteResult =
  | { choice: string; model: string; reason: string; score: number }
  | { choice: "local"; reason: string };

const COST_RANK: Record<PoolKind, number> = { free: 0, subscription: 1, metered: 2 };

/**
 * One window can take this step. Headroom is what is left after the owner reserve.
 * Window units are not carried on WindowState yet, so the estimate is compared as requests.
 * A window that resets before the step's estimated duration ends gives no usable headroom.
 */
function windowTakes(w: WindowState, step: RouteStep, now: string): boolean {
  const avail = w.limit * (1 - w.ownerReserve) - w.used;
  if (!(avail > 0)) return false;
  if (step.estUnits.requests > avail) return false;
  const reset = nextReset(w.anchor, now);
  if (reset !== null && Date.parse(reset) <= Date.parse(now) + step.estDurationMs) return false;
  return true;
}

function eligible(step: RouteStep, c: Candidate, cfg: RoutingConfig, now: string): boolean {
  if (!c.automatable) return false;
  if (c.pools.length === 0) return false;
  if (cfg.fit(step.kind, c.providerId) < cfg.floor(step.kind)) return false;
  // An event draws on every pool the candidate belongs to, so every window must take the step.
  return c.pools.every((p) => p.windows.every((w) => windowTakes(w, step, now)));
}

/** Most expensive pool kind the candidate draws on: a metered pool sets the cost. */
function worstKind(c: Candidate): PoolKind {
  return c.pools.reduce<PoolKind>(
    (worst, p) => (COST_RANK[p.kind] > COST_RANK[worst] ? p.kind : worst),
    "free",
  );
}

function durationWords(ms: number): string {
  if (ms < 3_600_000) return `${Math.max(1, Math.round(ms / 60_000))}m`;
  return `${Math.round(ms / 3_600_000)}h`;
}

/** Reason in plain words, naming the binding window's reset and what is left. */
function reasonFor(
  step: RouteStep,
  c: Candidate,
  topFit: boolean,
  now: string,
): string {
  const fitWord = topFit ? "best fit" : "good fit";
  const windows = c.pools.flatMap((p) => p.windows);
  if (windows.length === 0) return `${fitWord} for ${step.kind}; no window limits`;
  const binding = windows.reduce((lo, w) => (urgency([w], now) < urgency([lo], now) ? w : lo));
  const left = Math.round(remainingFraction(binding.limit, binding.used) * 100);
  const reset = nextReset(binding.anchor, now);
  const when = reset === null
    ? "no reset in view"
    : `resets in ${durationWords(Date.parse(reset) - Date.parse(now))}`;
  return `${fitWord} for ${step.kind}; ${when} with ${left}% left`;
}

/** Picks the best candidate for a step, or local when none can take it. */
export function route(
  step: RouteStep,
  candidates: Candidate[],
  cfg: RoutingConfig,
  now: string,
): RouteResult {
  if (step.private) return { choice: "local", reason: `private ${step.kind} step stays on this machine` };

  const open = candidates.filter((c) => eligible(step, c, cfg, now));
  if (open.length === 0) {
    return { choice: "local", reason: `no provider has headroom and fit for ${step.kind}` };
  }

  const scored = open.map((c) => {
    const fit = cfg.fit(step.kind, c.providerId);
    const kind = worstKind(c);
    const u = urgency(c.pools.flatMap((p) => p.windows), now);
    const remaining = Math.min(
      ...c.pools.flatMap((p) => p.windows.map((w) => remainingFraction(w.limit, w.used))),
      1,
    );
    return { c, fit, kind, remaining, s: score(fit, u, kind, cfg.score) };
  });

  scored.sort((a, b) =>
    b.s - a.s
    || COST_RANK[a.kind] - COST_RANK[b.kind]
    || b.remaining - a.remaining,
  );
  const best = scored[0];
  const topFit = best.fit >= Math.max(...scored.map((x) => x.fit));
  return {
    choice: best.c.providerId,
    model: best.c.model,
    reason: reasonFor(step, best.c, topFit, now),
    score: best.s,
  };
}

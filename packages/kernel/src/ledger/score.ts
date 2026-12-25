// Pure scoring for the best-fit router. Takes `now` as an ISO string; no clock reads.
import {
  timeLeftFraction,
  remainingFraction,
  type WindowAnchor,
} from "./windowMath.ts";

export type WindowState = {
  name: string;
  limit: number;
  used: number;
  anchor: WindowAnchor;
  /** Fraction of the limit the router never spends (0..1). */
  ownerReserve: number;
};

export type ScoreConfig = { boostWeight: number; boostCap: number; slowFloor: number };

export const DEFAULT_SCORE_CONFIG: ScoreConfig = { boostWeight: 0.5, boostCap: 2, slowFloor: 0.3 };

const METERED_COST_PENALTY = 0.85;
const MIN_TIME_LEFT = 1e-6;

function clamp(n: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, n));
}

/**
 * Ratio of headroom to time left for one window. Rolling windows count as 1.
 * A session that has not started has its whole length ahead, so its time left is 1.
 */
function windowRatio(w: WindowState, now: string): number {
  if (w.anchor.kind === "rolling") return 1;
  const timeLeft = w.anchor.kind === "session" && w.anchor.startedAt === null
    ? 1
    : timeLeftFraction(w.anchor, now) ?? 1;
  const headroom = Math.max(0, remainingFraction(w.limit, w.used) - w.ownerReserve);
  return headroom / Math.max(timeLeft, MIN_TIME_LEFT);
}

/** Lowest headroom-to-time-left ratio across the windows: the binding window. No windows gives 1. */
export function urgency(windows: WindowState[], now: string): number {
  if (windows.length === 0) return 1;
  return Math.min(...windows.map((w) => windowRatio(w, now)));
}

/** Pace multiplier: spending ahead of pace is boosted up to a cap, behind pace is floored. */
export function boost(u: number, cfg: ScoreConfig): number {
  if (u >= 1) return 1 + cfg.boostWeight * clamp(u - 1, 0, cfg.boostCap);
  return Math.max(cfg.slowFloor, u);
}

/** Fit times boost for free and subscription pools; metered pools get fit times a cost penalty only. */
export function score(
  fit: number,
  u: number,
  kind: "free" | "subscription" | "metered",
  cfg: ScoreConfig,
): number {
  if (kind === "metered") return fit * METERED_COST_PENALTY;
  return fit * boost(u, cfg);
}

// Pure window math for the usage ledger. Every function takes `now` as an ISO
// string so tests can pin the clock; nothing here reads the system time.

export type WindowAnchor =
  | { kind: "fixed"; start: string; resetAt: string }
  | { kind: "rolling"; lengthMs: number }
  | { kind: "session"; lengthMs: number; startedAt: string | null };

function clamp01(n: number): number {
  if (Number.isNaN(n)) return 0;
  return Math.min(1, Math.max(0, n));
}

/** Fraction of the window still to come at `now`; null when it has no fixed span to measure. */
export function timeLeftFraction(anchor: WindowAnchor, now: string): number | null {
  const at = Date.parse(now);
  if (anchor.kind === "rolling") return null;
  if (anchor.kind === "fixed") {
    const start = Date.parse(anchor.start);
    const end = Date.parse(anchor.resetAt);
    const total = end - start;
    if (!(total > 0)) return 0;
    return clamp01((end - at) / total);
  }
  if (anchor.startedAt === null) return null;
  const elapsed = at - Date.parse(anchor.startedAt);
  return clamp01(1 - elapsed / anchor.lengthMs);
}

/** Share of the limit still unused, clamped to 0..1. */
export function remainingFraction(limit: number, used: number): number {
  if (!(limit > 0)) return 0;
  return clamp01((limit - used) / limit);
}

/** The reset instant that applies at `now`, or null when there is none to report. */
export function nextReset(anchor: WindowAnchor, now: string): string | null {
  const at = Date.parse(now);
  if (anchor.kind === "rolling") return null;
  if (anchor.kind === "fixed") {
    return Date.parse(anchor.resetAt) > at ? anchor.resetAt : null;
  }
  if (anchor.startedAt === null) return null;
  const end = Date.parse(anchor.startedAt) + anchor.lengthMs;
  return end > at ? new Date(end).toISOString() : null;
}

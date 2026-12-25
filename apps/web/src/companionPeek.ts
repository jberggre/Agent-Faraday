import type { PeekSide } from "./companionLayout.ts";

// A peek happens every 20 to 40 seconds and lasts a few seconds. Both the
// timing and the side take an injected random source, so the schedule is testable.
export const PEEK_GAP_MIN_MS = 20000;
export const PEEK_GAP_SPAN_MS = 20000;
export const PEEK_HOLD_MS = 3500;

export function nextPeekAt(now: number, random: () => number): number {
  return now + PEEK_GAP_MIN_MS + random() * PEEK_GAP_SPAN_MS;
}

export function peekSideAt(random: () => number): PeekSide {
  return random() < 0.5 ? "left" : "right";
}

export function peekIsDue(now: number, nextAt: number): boolean {
  return now >= nextAt;
}

export function peekEndsAt(now: number): number {
  return now + PEEK_HOLD_MS;
}

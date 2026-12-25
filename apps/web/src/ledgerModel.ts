// View model for the read-only Allowances table. Pure: no React, no fetch, no clock. Every time is an ISO string
// and `now` is passed in, so the page and the tests agree on what "ago" means.

const MINUTE_MS = 60_000;
const HOUR_MS = 60 * MINUTE_MS;
const DAY_MS = 24 * HOUR_MS;

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

/** "Checked just now", "Checked 5 minutes ago" or "Not checked yet" when there has been no usage to go on. */
export function checkedLabel(lastEventAt: string | null, now: string): string {
  if (lastEventAt === null) return "Not checked yet";
  const then = Date.parse(lastEventAt);
  const at = Date.parse(now);
  if (Number.isNaN(then) || Number.isNaN(at)) return "Not checked yet";
  const age = Math.max(0, at - then);
  if (age < MINUTE_MS) return "Checked just now";
  if (age < HOUR_MS) return `Checked ${plural(Math.floor(age / MINUTE_MS), "minute")} ago`;
  if (age < DAY_MS) return `Checked ${plural(Math.floor(age / HOUR_MS), "hour")} ago`;
  return `Checked ${plural(Math.floor(age / DAY_MS), "day")} ago`;
}

/** The word shown for where a limit came from. "manual" is shown as "learned". Unknown values read as estimated. */
export function limitSourceBadge(source: string): string {
  if (source === "published") return "published";
  if (source === "manual") return "learned";
  return "estimated";
}

/** Bar length for the share left, kept between 0 and 1. A missing number draws an empty bar. */
export function barFraction(remaining: number): number {
  if (Number.isNaN(remaining)) return 0;
  return Math.min(1, Math.max(0, remaining));
}

/** "72% left", rounded to a whole percent. */
export function percentLeft(remaining: number): string {
  return `${Math.round(barFraction(remaining) * 100)}% left`;
}

/** When the window resets, or a plain note when the ledger has no reset time for it. */
export function resetLabel(resetAt: string | null): string {
  if (resetAt === null) return "No set reset time";
  const when = new Date(resetAt);
  if (Number.isNaN(when.getTime())) return "No set reset time";
  return `Resets ${when.toLocaleString()}`;
}

const UNIT_WORDS: Record<string, string> = { requests: "requests", messages: "messages", tokens_in: "tokens sent", tokens_out: "tokens received", usd: "US dollars" };

/** What one window may honestly say: a share left only when something was measured, and the limit as a limit. */
export function allowanceText(w: { remainingFraction: number | null; basis: string; limit: number; unit: string; limitSource: string }): { left: string; limit: string } {
  const amount = `${w.limit.toLocaleString("en-US")} ${UNIT_WORDS[w.unit] ?? w.unit}`;
  const limit = w.limitSource === "published" ? `${amount} (published)` : w.limitSource === "manual" ? `${amount} (learned)` : `About ${amount} (estimate)`;
  if (w.remainingFraction === null) return { left: "Not checked yet", limit };
  const from = w.basis === "reported" ? "from what the service reported" : "counting only what Faraday used";
  return { left: `${percentLeft(w.remainingFraction)}, ${from}`, limit };
}

/** Connected services, and installed ones not connected yet, go in the table; the rest are folded away. */
export function splitPools<T extends { link: { state: string } }>(pools: T[]): { shown: T[]; folded: T[] } {
  return { shown: pools.filter((p) => p.link.state !== "off"), folded: pools.filter((p) => p.link.state === "off") };
}

// Turns step outcomes (verify pass/fail, owner thumbs) into proposed fit changes.
// It never applies one: only applyFitUpdate (ledger/routingConfig.ts), the owner-approval
// path, moves a fit. Counts live in the ledger's fit_outcome table (ledger version 4).
// Nothing here reads the system clock; `now` is an ISO string.
import type { DatabaseSync } from "node:sqlite";
import { STEP_KINDS, type StepKind } from "@faraday/protocol";
import { loadRoutingConfig, proposeFitUpdate } from "../ledger/routingConfig.ts";

/** Outcomes needed for one (kind, provider) pair before a change is proposed. */
export const MIN_OUTCOMES = 5;
/** Largest move one proposal may make to a fit. */
export const MAX_FIT_STEP = 0.05;

export type Outcome = {
  kind: StepKind;
  provider: string;
  verifyPassed: boolean | null;
  ownerRating: "good" | "bad" | null;
};

export type OutcomeCounts = { good: number; bad: number };

/** The owner's rating wins over the verify result; with neither there is no signal. */
function signal(o: Outcome): "good" | "bad" | null {
  if (o.ownerRating !== null) return o.ownerRating;
  if (o.verifyPassed === null) return null;
  return o.verifyPassed ? "good" : "bad";
}

/** Counts since the last proposal for one pair. A pair never seen reads as zero. */
export function outcomeCounts(db: DatabaseSync, kind: StepKind, providerId: string): OutcomeCounts {
  const row = db
    .prepare("SELECT good, bad FROM fit_outcome WHERE step_kind = ? AND provider_id = ?")
    .get(kind, providerId) as OutcomeCounts | undefined;
  return row === undefined ? { good: 0, bad: 0 } : { good: row.good, bad: row.bad };
}

function clamp01(n: number): number {
  return Math.min(1, Math.max(0, n));
}

/** Three decimals keeps 0.5 + 0.05 at 0.55 instead of 0.5500000000000001. */
function round3(n: number): number {
  return Math.round(n * 1000) / 1000;
}

/**
 * Records one outcome. Once a pair has MIN_OUTCOMES counted outcomes, proposes a fit of
 * current + MAX_FIT_STEP x (good - bad) / total, clamped to 0..1, as a pending `measured`
 * change, and resets the pair's counts. The base is the applied fit, never a pending one.
 * Returns the proposal id, or null when nothing was proposed.
 */
export function proposeFromOutcome(db: DatabaseSync, o: Outcome, now: string): string | null {
  if (!(STEP_KINDS as readonly string[]).includes(o.kind)) {
    throw new RangeError(`unknown step kind ${o.kind}`);
  }
  const result = signal(o);
  if (result === null) return null;
  db.exec("BEGIN IMMEDIATE");
  try {
    const id = recordAndMaybePropose(db, o, result, now);
    db.exec("COMMIT");
    return id;
  } catch (err) {
    db.exec("ROLLBACK");
    throw err;
  }
}

function recordAndMaybePropose(db: DatabaseSync, o: Outcome, result: "good" | "bad", now: string): string | null {
  const before = outcomeCounts(db, o.kind, o.provider);
  const counts = {
    good: before.good + (result === "good" ? 1 : 0),
    bad: before.bad + (result === "bad" ? 1 : 0),
  };
  const total = counts.good + counts.bad;
  if (total < MIN_OUTCOMES) {
    writeCounts(db, o, counts, now);
    return null;
  }
  writeCounts(db, o, { good: 0, bad: 0 }, now);
  const current = loadRoutingConfig(db).fit(o.kind, o.provider);
  const step = (MAX_FIT_STEP * (counts.good - counts.bad)) / total;
  const target = round3(clamp01(current + step));
  if (target === current) return null;
  return proposeFitUpdate(
    db,
    {
      stepKind: o.kind,
      providerId: o.provider,
      value: target,
      source: "measured",
      reason: `${total} outcomes for ${o.kind} on ${o.provider}: ${counts.good} good, ${counts.bad} bad`,
    },
    now,
  );
}

function writeCounts(db: DatabaseSync, o: Outcome, counts: OutcomeCounts, now: string): void {
  db.prepare(
    `INSERT INTO fit_outcome (step_kind, provider_id, good, bad, updated_at) VALUES (?, ?, ?, ?, ?)
     ON CONFLICT(step_kind, provider_id) DO UPDATE SET good = excluded.good, bad = excluded.bad,
       updated_at = excluded.updated_at`,
  ).run(o.kind, o.provider, counts.good, counts.bad, now);
}

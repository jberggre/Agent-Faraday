// Database-backed routing config: score constants, fit floors, fit seeds and a version.
// A fit changes only through applyFitUpdate, which is the owner-approval path.
// Every write takes `now` as an ISO string; nothing reads the system clock.
import { randomUUID } from "node:crypto";
import type { DatabaseSync } from "node:sqlite";
import { STEP_KINDS, type StepKind } from "@faraday/protocol";
import { DEFAULT_SCORE_CONFIG, type ScoreConfig } from "./score.ts";
import type { RoutingConfig } from "./routingConfigTypes.ts";

/** Fit below this for a step kind removes the provider from consideration. Not from the spec: owner to confirm. */
export const DEFAULT_FIT_FLOOR = 0.3;

export type FitSource = "measured" | "owner-order";

export type FitChange = {
  stepKind: StepKind;
  providerId: string;
  value: number;
  source: FitSource;
  reason: string;
};

export interface LoadedRoutingConfig extends RoutingConfig {
  /** Bumped by every applied fit change. Seeded at 1. */
  readonly version: number;
}

type RoutingRow = { value: string };

function readRow(db: DatabaseSync, key: string): string | undefined {
  const row = db.prepare("SELECT value FROM routing_config WHERE key = ?").get(key) as RoutingRow | undefined;
  return row?.value;
}

function readNumber(db: DatabaseSync, key: string, fallback: number): number {
  const raw = readRow(db, key);
  if (raw === undefined) return fallback;
  const n = Number(raw);
  return Number.isFinite(n) ? n : fallback;
}

/** Inserts or replaces one routing row and bumps its own row version. */
export function upsertRoutingRow(db: DatabaseSync, key: string, value: string, now: string): void {
  db.prepare(
    `INSERT INTO routing_config (key, value, version, updated_at) VALUES (?, ?, 1, ?)
     ON CONFLICT(key) DO UPDATE SET value = excluded.value,
       version = routing_config.version + 1, updated_at = excluded.updated_at`,
  ).run(key, value, now);
}

export function fitKey(kind: StepKind, providerId: string): string {
  return `fit.${kind}.${providerId}`;
}

export function floorKey(kind: StepKind): string {
  return `floor.${kind}`;
}

const SCORE_KEYS: Record<keyof ScoreConfig, string> = {
  boostWeight: "score.boostWeight",
  boostCap: "score.boostCap",
  slowFloor: "score.slowFloor",
};

/**
 * Reads the routing config. Missing constants fall back to the code defaults; an unknown
 * provider has fit 0. Reads are live, so a fit applied after load is seen by the same object.
 */
export function loadRoutingConfig(db: DatabaseSync): LoadedRoutingConfig {
  const score: ScoreConfig = {
    boostWeight: readNumber(db, SCORE_KEYS.boostWeight, DEFAULT_SCORE_CONFIG.boostWeight),
    boostCap: readNumber(db, SCORE_KEYS.boostCap, DEFAULT_SCORE_CONFIG.boostCap),
    slowFloor: readNumber(db, SCORE_KEYS.slowFloor, DEFAULT_SCORE_CONFIG.slowFloor),
  };
  return {
    score,
    get version(): number {
      return readNumber(db, "config.version", 0);
    },
    fit(kind: StepKind, providerId: string): number {
      const raw = readRow(db, fitKey(kind, providerId));
      if (raw === undefined) return 0;
      return (JSON.parse(raw) as { fit: number }).fit;
    },
    floor(kind: StepKind): number {
      return readNumber(db, floorKey(kind), DEFAULT_FIT_FLOOR);
    },
  };
}

/** Writes a pending fit change. It does not move any fit until applyFitUpdate runs. */
export function proposeFitUpdate(db: DatabaseSync, change: FitChange, now: string): string {
  if (!(STEP_KINDS as readonly string[]).includes(change.stepKind)) {
    throw new RangeError(`unknown step kind ${change.stepKind}`);
  }
  if (!(Number.isFinite(change.value) && change.value >= 0 && change.value <= 1)) {
    throw new RangeError(`fit must be within 0..1, got ${change.value}`);
  }
  const id = randomUUID();
  db.prepare(
    `INSERT INTO fit_update (id, step_kind, provider_id, new_value, source, reason, status, proposed_at)
     VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)`,
  ).run(id, change.stepKind, change.providerId, change.value, change.source, change.reason, now);
  return id;
}

/**
 * Applies one pending fit change and bumps the config version, in one transaction.
 * Throws, and changes nothing, when the id is unknown or already applied.
 */
export function applyFitUpdate(db: DatabaseSync, id: string, now: string): void {
  db.exec("BEGIN IMMEDIATE");
  try {
    const row = db
      .prepare("SELECT step_kind, provider_id, new_value, source, status FROM fit_update WHERE id = ?")
      .get(id) as
      | { step_kind: StepKind; provider_id: string; new_value: number; source: FitSource; status: string }
      | undefined;
    if (row === undefined) throw new Error(`no fit update ${id}`);
    if (row.status !== "pending") throw new Error(`fit update ${id} is already ${row.status}`);
    const fit = JSON.stringify({ fit: row.new_value, source: row.source });
    upsertRoutingRow(db, fitKey(row.step_kind, row.provider_id), fit, now);
    const version = readNumber(db, "config.version", 0);
    upsertRoutingRow(db, "config.version", String(version + 1), now);
    db.prepare("UPDATE fit_update SET status = 'applied', applied_at = ? WHERE id = ?").run(now, id);
    db.exec("COMMIT");
  } catch (err) {
    db.exec("ROLLBACK");
    throw err;
  }
}

/**
 * Dismisses one pending fit change by marking its status 'rejected'.
 * Throws, and changes nothing, when the id is unknown or no longer pending.
 */
export function dismissFitUpdate(db: DatabaseSync, id: string): void {
  const row = db
    .prepare("SELECT status FROM fit_update WHERE id = ?")
    .get(id) as { status: string } | undefined;
  if (row === undefined) throw new Error(`no fit update ${id}`);
  if (row.status !== "pending") throw new Error(`fit update ${id} is already ${row.status}`);
  db.prepare("UPDATE fit_update SET status = 'rejected' WHERE id = ?").run(id);
}

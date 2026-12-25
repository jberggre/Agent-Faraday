// Read side of the usage ledger: turns stored events, corrections and holds into
// WindowState values for the pure scoring layer. Every time is an ISO string argument.
import type { DatabaseSync } from "node:sqlite";
import type { Units } from "@faraday/protocol";
import type { PoolKind } from "./routingConfigTypes.ts";
import type { WindowState } from "./score.ts";
import type { WindowAnchor } from "./windowMath.ts";

export type WindowUnit = "requests" | "tokens_in" | "tokens_out" | "messages" | "usd";

export interface WindowRead {
  windowId: string;
  limitSource: "published" | "estimated" | "manual";
  limit: number;
  unit: WindowUnit;
  /** What `used` rests on: nothing yet, Faraday's own count, or a figure the service reported. */
  basis: "none" | "counted" | "reported";
  state: WindowState;
}

export interface PoolRead {
  poolId: string;
  kind: PoolKind;
  windows: WindowRead[];
}

interface PoolRow {
  id: string;
  kind: PoolKind;
  owner_reserve: number;
}

interface WindowRow {
  id: string;
  name: string;
  unit: WindowUnit;
  limit_value: number;
  limit_source: "published" | "estimated" | "manual";
  anchor_kind: "fixed" | "rolling" | "session";
  length_ms: number | null;
  calendar_rule: string | null;
  timezone: string | null;
}

interface InstanceRow {
  id: string;
  start_at: string;
  reset_at: string;
}

const ZERO_UNITS: Units = { requests: 0, tokensIn: 0, tokensOut: 0, usd: 0 };

/** Normalises an ISO time to the canonical millisecond form so string comparison is ordering. */
export function canonicalIso(value: string): string {
  const ms = Date.parse(value);
  if (Number.isNaN(ms)) throw new Error(`invalid ISO time: ${value}`);
  return new Date(ms).toISOString();
}

/** Picks the raw number that a window's unit measures. Messages are counted as requests. */
export function unitValue(units: Units, unit: WindowUnit): number {
  if (unit === "tokens_in") return units.tokensIn;
  if (unit === "tokens_out") return units.tokensOut;
  if (unit === "usd") return units.usd;
  return units.requests;
}

function unitsFromRow(row: Record<string, unknown> | undefined): Units {
  if (row === undefined) return { ...ZERO_UNITS };
  return {
    requests: Number(row.requests ?? 0),
    tokensIn: Number(row.tokens_in ?? 0),
    tokensOut: Number(row.tokens_out ?? 0),
    usd: Number(row.usd ?? 0),
  };
}

/** Enabled pools that have a member row for this provider and model (or a `*` model). */
export function matchingPools(db: DatabaseSync, provider: string, model: string): PoolRow[] {
  return db
    .prepare(
      `SELECT DISTINCT p.id AS id, p.kind AS kind, p.owner_reserve AS owner_reserve
       FROM pool p JOIN pool_member m ON m.pool_id = p.id
       WHERE p.enabled = 1 AND m.provider = ? AND (m.model = ? OR m.model = '*')
       ORDER BY p.id`,
    )
    .all(provider, model) as unknown as PoolRow[];
}

/** Sum of events that count against a pool, from `lowerOp lower` up to and including `now`. */
function sumEvents(db: DatabaseSync, poolId: string, lowerOp: ">" | ">=", lower: string, now: string): Units {
  const row = db
    .prepare(
      `SELECT COALESCE(SUM(e.requests), 0) AS requests, COALESCE(SUM(e.tokens_in), 0) AS tokens_in,
              COALESCE(SUM(e.tokens_out), 0) AS tokens_out, COALESCE(SUM(e.usd), 0) AS usd
       FROM usage_event e
       WHERE e.at ${lowerOp} ? AND e.at <= ?
         AND EXISTS (SELECT 1 FROM pool_member m WHERE m.pool_id = ? AND m.provider = e.provider
                     AND (m.model = '*' OR m.model = e.model))`,
    )
    .get(lower, now, poolId) as Record<string, unknown> | undefined;
  return unitsFromRow(row);
}

function sumHolds(db: DatabaseSync, poolId: string, now: string): Units {
  const row = db
    .prepare(
      `SELECT COALESCE(SUM(requests), 0) AS requests, COALESCE(SUM(tokens_in), 0) AS tokens_in,
              COALESCE(SUM(tokens_out), 0) AS tokens_out, COALESCE(SUM(usd), 0) AS usd
       FROM reservation WHERE pool_id = ? AND expires_at > ?`,
    )
    .get(poolId, now) as Record<string, unknown> | undefined;
  return unitsFromRow(row);
}

const DAY_MS = 86_400_000;

function tzDateParts(ms: number, timeZone: string): { year: number; month: number; day: number } {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date(ms));
  const get = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? 0);
  return { year: get("year"), month: get("month"), day: get("day") };
}

function tzOffsetMs(instantMs: number, timeZone: string): number {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone,
    hourCycle: "h23",
    year: "numeric",
    month: "2-digit",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).formatToParts(new Date(instantMs));
  const get = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? 0);
  const asUtc = Date.UTC(get("year"), get("month") - 1, get("day"), get("hour") % 24, get("minute"), get("second"));
  return asUtc - Math.floor(instantMs / 1000) * 1000;
}

function tzMidnightMs(year: number, month: number, day: number, timeZone: string): number {
  const guess = Date.UTC(year, month - 1, day);
  const first = guess - tzOffsetMs(guess, timeZone);
  return guess - tzOffsetMs(first, timeZone);
}

function calendarBounds(rule: string | null, timezone: string | null, nowMs: number): { start: string; resetAt: string } | null {
  if (rule !== "daily" && rule !== "monthly") return null;
  const tz = timezone && timezone.trim() !== "" ? timezone : "UTC";
  if (tz === "UTC") {
    const d = new Date(nowMs);
    if (rule === "daily") {
      const startMs = Math.floor(nowMs / DAY_MS) * DAY_MS;
      return { start: new Date(startMs).toISOString(), resetAt: new Date(startMs + DAY_MS).toISOString() };
    }
    const startMs = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1);
    const resetMs = Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 1);
    return { start: new Date(startMs).toISOString(), resetAt: new Date(resetMs).toISOString() };
  }
  try {
    const { year, month, day } = tzDateParts(nowMs, tz);
    if (rule === "daily") {
      const startMs = tzMidnightMs(year, month, day, tz);
      const resetMs = tzMidnightMs(year, month, day + 1, tz);
      return { start: new Date(startMs).toISOString(), resetAt: new Date(resetMs).toISOString() };
    }
    const startMs = tzMidnightMs(year, month, 1, tz);
    const resetMs = tzMidnightMs(year, month + 1, 1, tz);
    return { start: new Date(startMs).toISOString(), resetAt: new Date(resetMs).toISOString() };
  } catch {
    return null;
  }
}

function autoOpenFixedInstance(db: DatabaseSync, win: WindowRow, now: string): InstanceRow | null {
  const bounds = calendarBounds(win.calendar_rule, win.timezone, Date.parse(now));
  if (bounds === null) return null;
  // After a limit error cut the period short, start the next instance from its reset_at.
  const last = db
    .prepare("SELECT MAX(reset_at) AS r FROM window_instance WHERE window_id = ? AND start_at >= ? AND reset_at <= ?")
    .get(win.id, bounds.start, now) as { r: string | null } | undefined;
  const start = last?.r ?? bounds.start;
  const id = `${win.id}@${start}`;
  db.prepare("INSERT OR IGNORE INTO window_instance (id, window_id, start_at, reset_at) VALUES (?, ?, ?, ?)")
    .run(id, win.id, start, bounds.resetAt);
  return currentInstance(db, win.id, now);
}

function currentInstance(db: DatabaseSync, windowId: string, now: string): InstanceRow | null {
  const row = db
    .prepare(
      `SELECT id, start_at, reset_at FROM window_instance
       WHERE window_id = ? AND start_at <= ? AND reset_at > ?
       ORDER BY start_at DESC LIMIT 1`,
    )
    .get(windowId, now, now) as unknown as InstanceRow | undefined;
  return row ?? null;
}

/** Latest correction on this instance that carries a remaining value. Other instances are ignored. */
function latestCorrection(db: DatabaseSync, instanceId: string, now: string): { at: string; remaining: number } | null {
  const row = db
    .prepare(
      `SELECT at, remaining FROM usage_correction
       WHERE window_instance_id = ? AND remaining IS NOT NULL AND at <= ?
       ORDER BY at DESC, id DESC LIMIT 1`,
    )
    .get(instanceId, now) as { at: string; remaining: number } | undefined;
  return row ?? null;
}

function readWindow(db: DatabaseSync, pool: PoolRow, win: WindowRow, now: string): WindowRead | null {
  const holds = unitValue(sumHolds(db, pool.id, now), win.unit);
  const lengthMs = win.length_ms ?? 0;
  let anchor: WindowAnchor;
  let eventsUsed: number;
  let reported = false;

  if (win.anchor_kind === "rolling") {
    const from = new Date(Date.parse(now) - lengthMs).toISOString();
    anchor = { kind: "rolling", lengthMs };
    eventsUsed = unitValue(sumEvents(db, pool.id, ">", from, now), win.unit);
  } else {
    let inst = currentInstance(db, win.id, now);
    if (inst === null && win.anchor_kind === "fixed") {
      inst = autoOpenFixedInstance(db, win, now);
    }
    if (inst === null) {
      // A fixed window with no calendar rule cannot be measured; a session has not started yet.
      if (win.anchor_kind === "fixed") return null;
      anchor = { kind: "session", lengthMs, startedAt: null };
      eventsUsed = 0;
    } else {
      anchor = win.anchor_kind === "fixed"
        ? { kind: "fixed", start: inst.start_at, resetAt: inst.reset_at }
        : { kind: "session", lengthMs, startedAt: inst.start_at };
      const corr = latestCorrection(db, inst.id, now);
      if (corr !== null) {
        const since = unitValue(sumEvents(db, pool.id, ">", corr.at, now), win.unit);
        eventsUsed = win.limit_value - (corr.remaining - since);
        reported = true;
      } else {
        eventsUsed = unitValue(sumEvents(db, pool.id, ">=", inst.start_at, now), win.unit);
      }
    }
  }

  return {
    windowId: win.id,
    limitSource: win.limit_source,
    limit: win.limit_value,
    unit: win.unit,
    basis: reported ? "reported" : eventsUsed > 0 ? "counted" : "none",
    state: {
      name: win.name,
      limit: win.limit_value,
      used: eventsUsed + holds,
      anchor,
      ownerReserve: pool.owner_reserve,
    },
  };
}

/** Reads one pool's windows at `now`. A fixed window with no open instance is left out. */
export function readPool(db: DatabaseSync, pool: PoolRow, now: string): PoolRead {
  const rows = db
    .prepare(
      `SELECT id, name, unit, limit_value, limit_source, anchor_kind, length_ms, calendar_rule, timezone
       FROM pool_window WHERE pool_id = ? ORDER BY name`,
    )
    .all(pool.id) as unknown as WindowRow[];
  const windows: WindowRead[] = [];
  for (const row of rows) {
    const read = readWindow(db, pool, row, now);
    if (read !== null) windows.push(read);
  }
  return { poolId: pool.id, kind: pool.kind, windows };
}

// Feeds what providers report about usage into the ledger: the OpenRouter key endpoint, rate-limit
// response headers, limit errors and the token counts of a gateway response. Every function takes
// `now` as an ISO string, never throws, and records nothing when the figure is missing or unclear.
// No key, header value or response body is ever written to the ledger, a log or an audit row.
import type { DatabaseSync } from "node:sqlite";
import type { LedgerStore } from "./ledgerStore.ts";
import { canonicalIso, type WindowUnit } from "./ledgerWindows.ts";

// Response shape from https://openrouter.ai/docs/api/api-reference/api-keys/get-current-key (read 2026-12-20):
// data.free_model_daily_requests { used, limit, remaining } and data.limit_remaining (USD credit, null when unlimited).
// data.label can preview the key, so only the two figures below are ever read.
export const OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key";

const PROBE_INTERVAL_MS = 5 * 60_000;
const PROBE_TIMEOUT_MS = 10_000;
const DAY_MS = 86_400_000;
const REQUEST_UNITS: WindowUnit[] = ["requests", "messages"];

type WindowRow = { id: string; unit: WindowUnit; anchor_kind: "fixed" | "rolling" | "session"; length_ms: number | null; calendar_rule: string | null; timezone: string | null };
export type CorrectionSource = "probe" | "limit-error";
export type Log = (message: string) => void;

// Last attempt per ledger and throttle key. Stamped before the work, so failures are throttled too.
const lastAttempt = new WeakMap<LedgerStore, Map<string, number>>();

function allow(ledger: LedgerStore, key: string, nowMs: number): boolean {
  let seen = lastAttempt.get(ledger);
  if (seen === undefined) {
    seen = new Map();
    lastAttempt.set(ledger, seen);
  }
  const last = seen.get(key);
  if (last !== undefined && nowMs - last < PROBE_INTERVAL_MS) return false;
  seen.set(key, nowMs);
  return true;
}

function finiteNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : undefined;
}

function isoOrUndefined(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? undefined : new Date(ms).toISOString();
}

/** "6m0s", "2m59.56s", "1h2m3s", "500ms" or bare seconds, in milliseconds. Undefined when unreadable. */
export function parseResetDuration(text: string): number | undefined {
  const value = text.trim();
  if (value === "") return undefined;
  if (/^\d+(?:\.\d+)?$/.test(value)) return Math.round(Number(value) * 1000);
  const m = value.match(/^(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?(?:(\d+(?:\.\d+)?)ms)?$/);
  if (!m || m.slice(1).every((part) => part === undefined)) return undefined;
  const [h, mi, s, ms] = m.slice(1).map((part) => Number(part ?? 0));
  return Math.round(h * 3_600_000 + mi * 60_000 + s * 1000 + ms);
}

/** A reset header as an ISO time: a duration, epoch seconds, or an HTTP date. */
function resetFromHeader(raw: string | null, nowMs: number): string | undefined {
  if (raw === null) return undefined;
  const text = raw.trim();
  if (/^\d{10}(?:\.\d+)?$/.test(text)) return new Date(Math.round(Number(text) * 1000)).toISOString();
  const ms = parseResetDuration(text);
  if (ms !== undefined) return new Date(nowMs + ms).toISOString();
  return isoOrUndefined(text);
}

function header(headers: Headers, names: string[]): string | null {
  for (const name of names) {
    const value = headers.get(name);
    if (value !== null) return value;
  }
  return null;
}

/** The reset a rate-limited response names, from Retry-After or a reset header. */
export function resetFromHeaders(headers: Headers, now: string): string | undefined {
  const nowMs = Date.parse(now);
  if (Number.isNaN(nowMs)) return undefined;
  return resetFromHeader(header(headers, ["retry-after"]), nowMs)
    ?? resetFromHeader(header(headers, ["x-ratelimit-reset-requests", "x-ratelimit-requests-reset"]), nowMs)
    ?? resetFromHeader(header(headers, ["x-ratelimit-reset-tokens", "x-ratelimit-tokens-reset"]), nowMs);
}

function currentInstance(db: DatabaseSync, windowId: string, now: string): string | null {
  const row = db
    .prepare("SELECT id FROM window_instance WHERE window_id = ? AND start_at <= ? AND reset_at > ? ORDER BY start_at DESC LIMIT 1")
    .get(windowId, now, now) as { id: string } | undefined;
  return row?.id ?? null;
}

/** The instance a correction lands on: the open one, one up to a concrete reset, or today's UTC day. */
function instanceFor(ledger: LedgerStore, w: WindowRow, now: string, resetAt: string | undefined): string | null {
  const open = currentInstance(ledger.db, w.id, now);
  if (open !== null) return open;
  if (resetAt !== undefined && resetAt > now) return ledger.openWindowInstance(w.id, now, resetAt);
  if (w.anchor_kind === "fixed" && w.calendar_rule === "daily" && w.timezone === "UTC") {
    const dayStart = Math.floor(Date.parse(now) / DAY_MS) * DAY_MS;
    const dayEnd = new Date(dayStart + DAY_MS).toISOString();
    // After a limit error cut today's instance short, the rest of the day gets a new one from that reset.
    const last = ledger.db
      .prepare("SELECT MAX(reset_at) AS r FROM window_instance WHERE window_id = ? AND start_at >= ? AND reset_at <= ?")
      .get(w.id, new Date(dayStart).toISOString(), now) as { r: string | null } | undefined;
    const start = last?.r ?? new Date(dayStart).toISOString();
    const id = ledger.openWindowInstance(w.id, start, dayEnd);
    return currentInstance(ledger.db, w.id, now) === id ? id : null;
  }
  return null;
}

/**
 * Writes a correction to each matching non-rolling window of `units` in the pool. Records nothing
 * when the reset falls inside a rolling window of those units (the figure is that window's, and a
 * rolling window takes no correction), or when no instance can be found.
 */
function correctWindow(ledger: LedgerStore, poolId: string, units: WindowUnit[], remaining: number | undefined,
  resetAt: string | undefined, now: string, source: CorrectionSource, allowMultiple = false): number {
  const rows = (ledger.db
    .prepare("SELECT id, unit, anchor_kind, length_ms, calendar_rule, timezone FROM pool_window WHERE pool_id = ?")
    .all(poolId) as unknown as WindowRow[]).filter((w) => units.includes(w.unit));
  if (resetAt !== undefined) {
    const untilReset = Date.parse(resetAt) - Date.parse(now);
    if (rows.some((w) => w.anchor_kind === "rolling" && (w.length_ms ?? 0) >= untilReset)) return 0;
  }
  const fixed = rows.filter((w) => w.anchor_kind !== "rolling");
  if (fixed.length === 0 || (!allowMultiple && fixed.length !== 1)) return 0;
  let written = 0;
  for (const w of fixed) {
    const instance = instanceFor(ledger, w, now, resetAt);
    if (instance === null) continue;
    ledger.addCorrection({ windowInstanceId: instance, at: now, remaining, resetAt, source });
    written += 1;
  }
  return written;
}

function quietly(fn: () => number, log?: Log, what = "usage"): number {
  try {
    return fn();
  } catch (error) {
    // The error class only: a message could carry a header value or a body.
    safeLog(log, `${what} not recorded (${error instanceof Error ? error.name : "error"})`);
    return 0;
  }
}

function safeLog(log: Log | undefined, message: string): void {
  try {
    log?.(message);
  } catch {
    // Logging never throws either.
  }
}

/**
 * Reads the OpenRouter key endpoint and stores its remaining figures as `probe` corrections on
 * `poolId`: free-model daily requests on the requests window, credit on a usd window. At most once
 * per 5 minutes per pool. Returns how many corrections were written; failure writes none.
 */
export async function probeOpenRouterKey(fetchFn: typeof fetch, key: string, now: string, ledger: LedgerStore,
  poolId: string, log?: Log): Promise<number> {
  try {
    const at = canonicalIso(now);
    if (!key || !allow(ledger, `probe:${poolId}`, Date.parse(at))) return 0;
    const res = await fetchFn(OPENROUTER_KEY_URL, {
      method: "GET",
      headers: { authorization: `Bearer ${key}` },
      signal: AbortSignal.timeout(PROBE_TIMEOUT_MS),
    });
    if (!res.ok) {
      await res.body?.cancel().catch(() => undefined);
      safeLog(log, `openrouter key probe skipped (HTTP ${res.status})`);
      return 0;
    }
    const body = (await res.json()) as { data?: { limit_remaining?: unknown; limit_reset?: unknown; free_model_daily_requests?: { remaining?: unknown } } };
    const data = body?.data;
    if (data === undefined || data === null || typeof data !== "object") return 0;
    let written = 0;
    const freeLeft = finiteNumber(data.free_model_daily_requests?.remaining);
    if (freeLeft !== undefined) {
      written += quietly(() => correctWindow(ledger, poolId, REQUEST_UNITS, freeLeft, undefined, at, "probe"), log);
    }
    const credit = finiteNumber(data.limit_remaining);
    if (credit !== undefined) {
      const reset = isoOrUndefined(data.limit_reset);
      written += quietly(() => correctWindow(ledger, poolId, ["usd"], credit, reset, at, "probe"), log);
    }
    return written;
  } catch (error) {
    safeLog(log, `openrouter key probe failed (${error instanceof Error ? error.name : "error"})`);
    return 0;
  }
}

/**
 * Stores x-ratelimit-remaining-requests / -tokens (or the x-ratelimit-requests-remaining spelling)
 * as `probe` corrections, with resets read from the matching reset header. Tokens land on a
 * tokens_in window. At most once per 5 minutes per pool. Returns how many corrections were written.
 */
export function recordRateLimitHeaders(ledger: LedgerStore, poolId: string, headers: Headers, now: string, log?: Log): number {
  return quietly(() => {
    const at = canonicalIso(now);
    const nowMs = Date.parse(at);
    const kinds: Array<{ units: WindowUnit[]; remaining: string[]; reset: string[] }> = [
      { units: REQUEST_UNITS, remaining: ["x-ratelimit-remaining-requests", "x-ratelimit-requests-remaining"],
        reset: ["x-ratelimit-reset-requests", "x-ratelimit-requests-reset"] },
      { units: ["tokens_in"], remaining: ["x-ratelimit-remaining-tokens", "x-ratelimit-tokens-remaining"],
        reset: ["x-ratelimit-reset-tokens", "x-ratelimit-tokens-reset"] },
    ];
    const found = kinds
      .map((k) => ({ ...k, value: header(headers, k.remaining) }))
      .filter((k) => k.value !== null && /^\d+(?:\.\d+)?$/.test(k.value.trim()));
    if (found.length === 0 || !allow(ledger, `headers:${poolId}`, nowMs)) return 0;
    let written = 0;
    for (const k of found) {
      const reset = resetFromHeader(header(headers, k.reset), nowMs);
      written += correctWindow(ledger, poolId, k.units, Number(k.value), reset, at, "probe");
    }
    return written;
  }, log, "rate-limit headers");
}

/** After a limit error: each matching fixed window in the pool is full until the reset. Returns corrections written. */
export function recordLimitReset(ledger: LedgerStore, poolId: string, resetAt: string | undefined, now: string, log?: Log): number {
  return quietly(() => {
    if (resetAt === undefined) return 0;
    const at = canonicalIso(now);
    const reset = canonicalIso(resetAt);
    if (reset <= at) return 0;
    return correctWindow(ledger, poolId, ["requests", "messages", "tokens_in", "tokens_out", "usd"], 0, reset, at, "limit-error", true);
  }, log, "limit reset");
}

export type LimitErrorInput = { provider: string; model: string; at: string; idemKey: string; resetAt?: string };

/**
 * Records a limit error through the ledger's own lowering (a `limit-error` event of one request), then
 * marks each matching pool full until the reset. A repeated idemKey is a duplicate and changes nothing.
 */
export function recordLimitError(ledger: LedgerStore, e: LimitErrorInput, log?: Log): "recorded" | "duplicate" | "skipped" {
  try {
    const at = canonicalIso(e.at);
    const result = ledger.recordUsage({ idemKey: e.idemKey, at, provider: e.provider, model: e.model, stepKind: "chat",
      source: "limit-error", requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 });
    if (result === "recorded") {
      for (const pool of ledger.windowsFor(e.provider, e.model, at)) recordLimitReset(ledger, pool.poolId, e.resetAt, at, log);
    }
    return result;
  } catch (error) {
    safeLog(log, `limit error not recorded (${error instanceof Error ? error.name : "error"})`);
    return "skipped";
  }
}

export type GatewayUsage = { provider: string; model: string; tokensIn: number; tokensOut: number; at: string };

/**
 * One gateway response as a usage event: one request plus the response's token counts. `key` is the
 * idempotency key, so a retry of the same response counts once. The cost estimate is not used.
 * Skipped when the pool does not hold this provider and model or the counts are not numbers.
 */
export function recordGatewayUsage(ledger: LedgerStore, poolId: string, usage: GatewayUsage, key: string): "recorded" | "duplicate" | "skipped" {
  try {
    const tokensIn = finiteNumber(usage.tokensIn);
    const tokensOut = finiteNumber(usage.tokensOut);
    if (tokensIn === undefined || tokensOut === undefined || !key) return "skipped";
    const at = canonicalIso(usage.at);
    if (!ledger.windowsFor(usage.provider, usage.model, at).some((p) => p.poolId === poolId)) return "skipped";
    return ledger.recordUsage({ idemKey: `gateway:${key}`, at, provider: usage.provider, model: usage.model, stepKind: "chat",
      source: "faraday", requests: 1, tokensIn, tokensOut, usd: 0 });
  } catch {
    return "skipped";
  }
}

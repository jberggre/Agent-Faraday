// Write side of the usage ledger: events, corrections and holds. Times are ISO string
// arguments; the store never reads the system clock. Reads live in ledgerWindows.ts.
import type { DatabaseSync } from "node:sqlite";
import type { Units } from "@faraday/protocol";
import { migrateLedger } from "./schema.ts";
import type { PoolKind } from "./routingConfigTypes.ts";
import type { WindowState } from "./score.ts";
import { canonicalIso, matchingPools, readPool, type PoolRead } from "./ledgerWindows.ts";

export type Reservation = { runId: string; stepId: string; poolId: string; units: Units; expiresAt: string };

export type Correction = {
  windowInstanceId: string;
  at: string;
  remaining?: number;
  resetAt?: string;
  source: "probe" | "manual" | "limit-error";
};

export type UsageEvent = Units & {
  idemKey: string;
  at: string;
  provider: string;
  model: string;
  stepKind: string;
  source: "faraday" | "limit-error" | "probe" | "manual";
};

export type { PoolKind, WindowState };

let savepointCounter = 0;

export class LedgerStore {
  readonly db: DatabaseSync;

  constructor(db: DatabaseSync) {
    this.db = db;
    migrateLedger(db);
  }

  /** Records one usage event. A repeated `idemKey` is a duplicate and counts once. */
  recordUsage(e: UsageEvent): "recorded" | "duplicate" {
    return this.inSavepoint(() => {
      const at = canonicalIso(e.at);
      // A limit error is evidence about the limit, so read the pools as they were before it.
      const before = e.source === "limit-error" ? this.readPools(e.provider, e.model, at) : [];
      const result = this.db
        .prepare(
          `INSERT OR IGNORE INTO usage_event
             (idem_key, at, provider, model, step_kind, source, requests, tokens_in, tokens_out, usd)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
        )
        .run(e.idemKey, at, e.provider, e.model, e.stepKind, e.source,
          e.requests, e.tokensIn, e.tokensOut, e.usd);
      if (Number(result.changes) === 0) return "duplicate";
      if (e.source === "limit-error") this.lowerEstimatedLimits(before, e.provider, e.model, at);
      return "recorded";
    });
  }

  /** Stores what the provider reported. Only a correction on the current instance counts. */
  addCorrection(c: Correction): void {
    const at = canonicalIso(c.at);
    const inst = this.db
      .prepare("SELECT reset_at FROM window_instance WHERE id = ?")
      .get(c.windowInstanceId) as { reset_at: string } | undefined;
    if (inst === undefined) throw new Error(`unknown window instance: ${c.windowInstanceId}`);
    if (canonicalIso(inst.reset_at) <= at) return; // finished instance: ignored
    this.inSavepoint(() => {
      this.db
        .prepare(
          "INSERT INTO usage_correction (window_instance_id, at, remaining, reset_at, source) VALUES (?, ?, ?, ?, ?)",
        )
        .run(c.windowInstanceId, at, c.remaining ?? null, c.resetAt ? canonicalIso(c.resetAt) : null, c.source);
      if (c.resetAt !== undefined) {
        this.db
          .prepare("UPDATE window_instance SET reset_at = ? WHERE id = ?")
          .run(canonicalIso(c.resetAt), c.windowInstanceId);
      }
    });
  }

  /** Opens a fixed or session period for a window. Calling it again for the same start is a no-op. */
  openWindowInstance(windowId: string, startAt: string, resetAt: string): string {
    const start = canonicalIso(startAt);
    const reset = canonicalIso(resetAt);
    const id = `${windowId}@${start}`;
    this.db
      .prepare("INSERT OR IGNORE INTO window_instance (id, window_id, start_at, reset_at) VALUES (?, ?, ?, ?)")
      .run(id, windowId, start, reset);
    return id;
  }

  /** Holds units against a pool until the step is released or the hold expires. */
  reserve(r: Reservation): void {
    this.db
      .prepare(
        `INSERT OR REPLACE INTO reservation
           (run_id, step_id, pool_id, requests, tokens_in, tokens_out, usd, expires_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
      )
      .run(r.runId, r.stepId, r.poolId, r.units.requests, r.units.tokensIn, r.units.tokensOut, r.units.usd,
        canonicalIso(r.expiresAt));
  }

  /** Drops the step's holds. An actual replaces the estimate by being recorded as usage. */
  release(runId: string, stepId: string, actual?: UsageEvent): void {
    this.inSavepoint(() => {
      this.db.prepare("DELETE FROM reservation WHERE run_id = ? AND step_id = ?").run(runId, stepId);
      if (actual !== undefined) this.recordUsage(actual);
    });
  }

  /** Removes holds whose expiry has passed at `now`. Returns how many were removed. */
  expireReservations(now: string): number {
    const result = this.db
      .prepare("DELETE FROM reservation WHERE expires_at <= ?")
      .run(canonicalIso(now));
    return Number(result.changes);
  }

  /** Per matching pool, the windows as they stand at `now`, with holds counted. */
  windowsFor(provider: string, model: string, now: string): Array<{ poolId: string; kind: PoolKind; windows: WindowState[] }> {
    return this.readPools(provider, model, canonicalIso(now)).map((p) => ({
      poolId: p.poolId,
      kind: p.kind,
      windows: p.windows.map((w) => w.state),
    }));
  }

  private readPools(provider: string, model: string, now: string): PoolRead[] {
    return matchingPools(this.db, provider, model).map((pool) => readPool(this.db, pool, now));
  }

  /**
   * A limit error with no estimated limit explained by the ledger lowers the estimated limits
   * of the windows that were under 100% before the error. Published and manual limits are never changed.
   */
  private lowerEstimatedLimits(before: PoolRead[], provider: string, model: string, at: string): void {
    const after = new Map<string, number>();
    for (const pool of this.readPools(provider, model, at)) {
      for (const w of pool.windows) after.set(w.windowId, w.state.used);
    }
    for (const pool of before) {
      for (const w of pool.windows) {
        if (w.limitSource !== "estimated" || w.state.used >= w.limit) continue;
        const used = after.get(w.windowId);
        if (used === undefined || used <= 0 || used >= w.limit) continue; // only ever lowers
        this.db.prepare("UPDATE pool_window SET limit_value = ? WHERE id = ?").run(used, w.windowId);
      }
    }
  }

  private inSavepoint<T>(fn: () => T): T {
    savepointCounter += 1;
    const name = `ledger_sp_${savepointCounter}`;
    this.db.exec(`SAVEPOINT ${name}`);
    try {
      const out = fn();
      this.db.exec(`RELEASE ${name}`);
      return out;
    } catch (err) {
      this.db.exec(`ROLLBACK TO ${name}`);
      this.db.exec(`RELEASE ${name}`);
      throw err;
    }
  }
}

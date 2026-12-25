// Seed rows for the routing config, pools and windows. Idempotent: INSERT OR IGNORE means
// a second run, or a run after an applied fit change, never overwrites what is stored.
// No fit here is measured: the repo has no scoreboard, so every seed is `owner-order` at 0.5.
import type { DatabaseSync } from "node:sqlite";
import { STEP_KINDS } from "@faraday/protocol";
import { HELPER_ADAPTERS } from "../helperRegistry.ts";
import { DEFAULT_SCORE_CONFIG } from "./score.ts";
import { DEFAULT_FIT_FLOOR, fitKey, floorKey } from "./routingConfig.ts";

const SEED_FIT = 0.5;

/** Helpers from the registry (not web drivers), plus two free API providers with published or estimated limits. */
export const SEED_PROVIDER_IDS: string[] = [
  ...HELPER_ADAPTERS.filter((a) => a.kind !== "web").map((a) => a.id),
  "openrouter",
  "sambanova",
];

type SeedWindow = {
  name: string;
  unit: "requests" | "tokens_in";
  limit: number;
  limitSource: "published" | "estimated";
  anchor: { kind: "fixed"; calendarRule: string; timezone: string | null } | { kind: "rolling"; lengthMs: number };
};

type SeedPool = { id: string; label: string; members: string[]; windows: SeedWindow[] };

// Limits: "published" only where the onboarding research cites an official page
// (Gemini CLI daily, Copilot Free monthly completions). Everything else is "estimated".
// Gemini's daily reset is taken from the Gemini API docs (midnight Pacific); the CLI rule is unconfirmed.
const SEED_POOLS: SeedPool[] = [
  {
    id: "pool-gemini-cli",
    label: "Gemini CLI, Google sign-in",
    members: ["gemini"],
    windows: [{
      name: "daily",
      unit: "requests",
      limit: 1000,
      limitSource: "published",
      anchor: { kind: "fixed", calendarRule: "daily", timezone: "America/Los_Angeles" },
    }],
  },
  {
    id: "pool-copilot-free",
    label: "GitHub Copilot Free",
    members: ["copilot"],
    windows: [{
      name: "monthly completions",
      unit: "requests",
      limit: 2000,
      limitSource: "published",
      anchor: { kind: "fixed", calendarRule: "monthly", timezone: null },
    }],
  },
  {
    id: "pool-openrouter-free",
    label: "OpenRouter free models",
    members: ["openrouter"],
    windows: [
      { name: "per minute", unit: "requests", limit: 20, limitSource: "estimated",
        anchor: { kind: "rolling", lengthMs: 60_000 } },
      { name: "daily", unit: "requests", limit: 50, limitSource: "estimated",
        anchor: { kind: "fixed", calendarRule: "daily", timezone: "UTC" } },
    ],
  },
  {
    id: "pool-sambanova-free",
    label: "SambaNova Cloud free tier",
    members: ["sambanova"],
    windows: [
      { name: "daily requests", unit: "requests", limit: 20, limitSource: "estimated",
        anchor: { kind: "fixed", calendarRule: "daily", timezone: null } },
      { name: "daily tokens in", unit: "tokens_in", limit: 200_000, limitSource: "estimated",
        anchor: { kind: "fixed", calendarRule: "daily", timezone: null } },
    ],
  },
  // Antigravity publishes no number ("a meaningful quota"), so its pool carries no window.
  { id: "pool-agy-free", label: "Antigravity free", members: ["agy"], windows: [] },
];

function seedRouting(db: DatabaseSync, now: string): void {
  for (const kind of STEP_KINDS) {
    upsertIfMissing(db, floorKey(kind), String(DEFAULT_FIT_FLOOR), now);
    for (const providerId of SEED_PROVIDER_IDS) {
      upsertIfMissing(db, fitKey(kind, providerId), JSON.stringify({ fit: SEED_FIT, source: "owner-order" }), now);
    }
  }
  upsertIfMissing(db, "score.boostWeight", String(DEFAULT_SCORE_CONFIG.boostWeight), now);
  upsertIfMissing(db, "score.boostCap", String(DEFAULT_SCORE_CONFIG.boostCap), now);
  upsertIfMissing(db, "score.slowFloor", String(DEFAULT_SCORE_CONFIG.slowFloor), now);
  upsertIfMissing(db, "config.version", "1", now);
}

function upsertIfMissing(db: DatabaseSync, key: string, value: string, now: string): void {
  db.prepare("INSERT OR IGNORE INTO routing_config (key, value, version, updated_at) VALUES (?, ?, 1, ?)")
    .run(key, value, now);
}

function seedPools(db: DatabaseSync): void {
  for (const pool of SEED_POOLS) {
    db.prepare("INSERT OR IGNORE INTO pool (id, label, kind) VALUES (?, ?, 'free')").run(pool.id, pool.label);
    for (const provider of pool.members) {
      db.prepare("INSERT OR IGNORE INTO pool_member (pool_id, provider, model) VALUES (?, ?, '*')")
        .run(pool.id, provider);
    }
    for (const w of pool.windows) {
      const id = `${pool.id}:${w.name}`;
      if (w.anchor.kind === "fixed") {
        db.prepare(
          `INSERT OR IGNORE INTO pool_window
             (id, pool_id, name, unit, limit_value, limit_source, anchor_kind, length_ms, calendar_rule, timezone)
           VALUES (?, ?, ?, ?, ?, ?, 'fixed', NULL, ?, ?)`,
        ).run(id, pool.id, w.name, w.unit, w.limit, w.limitSource, w.anchor.calendarRule, w.anchor.timezone);
      } else {
        db.prepare(
          `INSERT OR IGNORE INTO pool_window
             (id, pool_id, name, unit, limit_value, limit_source, anchor_kind, length_ms, calendar_rule, timezone)
           VALUES (?, ?, ?, ?, ?, ?, 'rolling', ?, NULL, NULL)`,
        ).run(id, pool.id, w.name, w.unit, w.limit, w.limitSource, w.anchor.lengthMs);
      }
    }
  }
}

/** Writes all seed rows. Safe to run any number of times; migrateLedger must run first. */
export function seedRoutingConfig(db: DatabaseSync, now: string): void {
  seedRouting(db, now);
  seedPools(db);
}

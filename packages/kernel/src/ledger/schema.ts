// Usage ledger schema and migrator. Owns only its own tables plus `ledger_meta`.
// It never reads or writes `PRAGMA user_version`: the store.ts split migrations own that.
import type { DatabaseSync } from "node:sqlite";

export const LEDGER_VERSION = 6;
const FIRST_LEDGER_VERSION = 1;

// Version 2: proposed fit changes. Only applyFitUpdate (routingConfig.ts) moves a fit.
const LEDGER_V2_TABLES = `
CREATE TABLE IF NOT EXISTS fit_update (
  id TEXT PRIMARY KEY,
  step_kind TEXT NOT NULL,
  provider_id TEXT NOT NULL,
  new_value REAL NOT NULL CHECK (new_value >= 0 AND new_value <= 1),
  source TEXT NOT NULL CHECK (source IN ('measured', 'owner-order')),
  reason TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'applied', 'rejected')),
  proposed_at TEXT NOT NULL,
  applied_at TEXT
);
`;

// Version 3: routed plans. The stored plan is the JSON body; state and approval time are columns.
const LEDGER_V3_TABLES = `
CREATE TABLE IF NOT EXISTS routing_plan (
  id TEXT PRIMARY KEY,
  state TEXT NOT NULL CHECK (state IN ('proposed', 'approved', 'rejected', 'running', 'done', 'failed')),
  body TEXT NOT NULL,
  approved_at TEXT
);
`;

// Version 4: outcome counts per (step kind, provider) since the last proposed fit change.
// Written only by planner/outcomes.ts; a proposal resets the pair to zero.
const LEDGER_V4_TABLES = `
CREATE TABLE IF NOT EXISTS fit_outcome (
  step_kind TEXT NOT NULL,
  provider_id TEXT NOT NULL,
  good INTEGER NOT NULL DEFAULT 0 CHECK (good >= 0),
  bad INTEGER NOT NULL DEFAULT 0 CHECK (bad >= 0),
  updated_at TEXT NOT NULL,
  PRIMARY KEY (step_kind, provider_id)
);
`;

// Version 5: persists the session a routed plan belongs to across daemon restarts.
const LEDGER_V5_TABLES = `
CREATE TABLE IF NOT EXISTS routing_plan_session (
  plan_id TEXT PRIMARY KEY REFERENCES routing_plan(id),
  session_id TEXT NOT NULL
);
`;

// Version 6: persists a plan's last DispatchResult (including LocalOffer) across daemon restarts.
const LEDGER_V6_TABLES = `
CREATE TABLE IF NOT EXISTS routing_plan_last_run (
  plan_id TEXT PRIMARY KEY REFERENCES routing_plan(id),
  json TEXT NOT NULL
);
`;

const LEDGER_TABLES = `
CREATE TABLE IF NOT EXISTS pool (
  id TEXT PRIMARY KEY,
  label TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('free', 'subscription', 'metered')),
  enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
  owner_reserve REAL NOT NULL DEFAULT 0 CHECK (owner_reserve >= 0 AND owner_reserve <= 1)
);

CREATE TABLE IF NOT EXISTS pool_member (
  pool_id TEXT NOT NULL REFERENCES pool(id),
  provider TEXT NOT NULL,
  model TEXT NOT NULL DEFAULT '*',
  PRIMARY KEY (pool_id, provider, model)
);

CREATE TABLE IF NOT EXISTS pool_window (
  id TEXT PRIMARY KEY,
  pool_id TEXT NOT NULL REFERENCES pool(id),
  name TEXT NOT NULL,
  unit TEXT NOT NULL CHECK (unit IN ('requests', 'tokens_in', 'tokens_out', 'messages', 'usd')),
  limit_value REAL NOT NULL CHECK (limit_value > 0),
  limit_source TEXT NOT NULL CHECK (limit_source IN ('published', 'estimated', 'manual')),
  anchor_kind TEXT NOT NULL CHECK (anchor_kind IN ('fixed', 'rolling', 'session')),
  length_ms INTEGER,
  calendar_rule TEXT,
  timezone TEXT,
  UNIQUE (pool_id, name),
  CHECK (anchor_kind = 'fixed' OR length_ms IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS window_instance (
  id TEXT PRIMARY KEY,
  window_id TEXT NOT NULL REFERENCES pool_window(id),
  start_at TEXT NOT NULL,
  reset_at TEXT NOT NULL,
  UNIQUE (window_id, start_at),
  CHECK (reset_at > start_at)
);

CREATE TABLE IF NOT EXISTS usage_event (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  idem_key TEXT NOT NULL UNIQUE,
  at TEXT NOT NULL,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  step_kind TEXT NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('faraday', 'limit-error', 'probe', 'manual')),
  requests REAL NOT NULL DEFAULT 0,
  tokens_in REAL NOT NULL DEFAULT 0,
  tokens_out REAL NOT NULL DEFAULT 0,
  usd REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS usage_correction (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  window_instance_id TEXT NOT NULL REFERENCES window_instance(id),
  at TEXT NOT NULL,
  remaining REAL,
  reset_at TEXT,
  source TEXT NOT NULL CHECK (source IN ('probe', 'manual', 'limit-error'))
);

CREATE TABLE IF NOT EXISTS reservation (
  run_id TEXT NOT NULL,
  step_id TEXT NOT NULL,
  pool_id TEXT NOT NULL REFERENCES pool(id),
  requests REAL NOT NULL DEFAULT 0,
  tokens_in REAL NOT NULL DEFAULT 0,
  tokens_out REAL NOT NULL DEFAULT 0,
  usd REAL NOT NULL DEFAULT 0,
  expires_at TEXT NOT NULL,
  PRIMARY KEY (run_id, step_id, pool_id)
);

CREATE TABLE IF NOT EXISTS routing_config (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT
);
`;

/**
 * Creates the ledger tables if they are missing. Idempotent: running it again leaves
 * the schema and the stored version unchanged. `user_version` is not touched.
 */
export function migrateLedger(db: DatabaseSync): void {
  db.exec("CREATE TABLE IF NOT EXISTS ledger_meta (version INTEGER NOT NULL)");
  const row = db.prepare("SELECT version FROM ledger_meta LIMIT 1").get() as { version: number } | undefined;
  if (row === undefined) {
    db.prepare("INSERT INTO ledger_meta (version) VALUES (?)").run(FIRST_LEDGER_VERSION);
  }
  db.exec(LEDGER_TABLES);
  const stored = db.prepare("SELECT version FROM ledger_meta LIMIT 1").get() as { version: number };
  if (stored.version < 2) {
    db.exec(LEDGER_V2_TABLES);
    db.prepare("UPDATE ledger_meta SET version = ?").run(2);
  }
  if (stored.version < 3) {
    db.exec(LEDGER_V3_TABLES);
    db.prepare("UPDATE ledger_meta SET version = ?").run(3);
  }
  if (stored.version < 4) {
    db.exec(LEDGER_V4_TABLES);
    db.prepare("UPDATE ledger_meta SET version = ?").run(4);
  }
  if (stored.version < 5) {
    db.exec(LEDGER_V5_TABLES);
    db.prepare("UPDATE ledger_meta SET version = ?").run(5);
  }
  if (stored.version < 6) {
    db.exec(LEDGER_V6_TABLES);
    db.prepare("UPDATE ledger_meta SET version = ?").run(6);
  }
}

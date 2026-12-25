// The one way to open the usage ledger file: <dataDir>/ledger.db, migrated and seeded (both are safe to repeat).
// Shadow mode and the allowances page both call this so there is a single opener and a single seeding path.
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { seedRoutingConfig } from "./seed.ts";
import { migrateLedger } from "./schema.ts";

export function openLedger(dataDir: string, now: string): DatabaseSync {
  const db = new DatabaseSync(join(dataDir, "ledger.db"));
  try {
    db.exec("PRAGMA journal_mode = WAL; PRAGMA busy_timeout = 5000;");
    migrateLedger(db);
    seedRoutingConfig(db, now);
  } catch (error) {
    db.close();
    throw error;
  }
  return db;
}

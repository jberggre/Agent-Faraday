// One safety copy of chats and settings a day, keeping the newest few. The copies live in <data folder>/backups/daily,
// so Faraday's own file tools and commands cannot read them, and only their owner can open them. Sign-in keys are not
// copied. A deleted chat is taken out of the copies too, and out of backups made by hand in <data folder>/backups.
import { chmodSync, copyFileSync, existsSync, mkdirSync, readdirSync, renameSync, rmSync, statSync, statfsSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { Store } from "@faraday/kernel";
import type { FaradayService } from "@faraday/kernel";

export const COPIES_KEPT = 5;
const DAY_NAME = /^\d{4}-\d{2}-\d{2}$/;
const CHECK_EVERY_MS = 60 * 60 * 1000;
const FIRST_CHECK_MS = 60_000;
/** Settings files that may hold a sign-in key. */
const KEY_FILE = /secret|token|key|auth|credential/i;

export const copiesDir = (dataDir: string): string => join(dataDir, "backups", "daily");

const dayName = (now: Date): string =>
  `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;

const days = (root: string): string[] => (existsSync(root) ? readdirSync(root).filter((name) => DAY_NAME.test(name)).sort() : []);

function intact(path: string): boolean {
  let db: DatabaseSync | undefined;
  try {
    db = new DatabaseSync(path, { readOnly: true });
    return (db.prepare("PRAGMA integrity_check").get() as { integrity_check?: string }).integrity_check === "ok";
  } catch {
    return false;
  } finally {
    db?.close();
  }
}

/** Makes today's copy unless it is already there. Returns its folder, or null when nothing was made. */
export function makeDailyCopy(service: FaradayService, now = new Date()): string | null {
  if (!service.config.config.harness.safetyCopy) return null;
  const root = copiesDir(service.dataDir);
  const target = join(root, dayName(now));
  if (existsSync(target)) return null;
  mkdirSync(root, { recursive: true, mode: 0o700 });
  chmodSync(root, 0o700);
  for (const name of readdirSync(root)) if (name.startsWith(".new-")) rmSync(join(root, name), { recursive: true, force: true });

  // A copy must never be what fills the disk.
  const size = statSync(join(service.dataDir, "faraday.db")).size;
  const space = statfsSync(root);
  if (Number(space.bavail) * Number(space.bsize) < size * 2 + 200 * 1024 * 1024) {
    service.audit("ops.safety-copy", "No safety copy today: the disk is nearly full.");
    return null;
  }

  const fresh = join(root, `.new-${process.pid}`);
  mkdirSync(join(fresh, "config"), { recursive: true, mode: 0o700 });
  try {
    const database = join(fresh, "faraday.db");
    // VACUUM INTO gives one whole, consistent file while Faraday keeps working.
    service.store.db.prepare("VACUUM INTO ?").run(database);
    chmodSync(database, 0o600);
    if (!intact(database)) throw new Error("the copy did not pass its check");
    for (const name of readdirSync(service.config.configDir)) {
      const from = join(service.config.configDir, name);
      if (!name.endsWith(".json") || KEY_FILE.test(name) || !statSync(from).isFile()) continue;
      copyFileSync(from, join(fresh, "config", name));
      chmodSync(join(fresh, "config", name), 0o600);
    }
    renameSync(fresh, target);
  } catch (error) {
    rmSync(fresh, { recursive: true, force: true });
    service.audit("ops.safety-copy", `The safety copy failed: ${error instanceof Error ? error.message : String(error)}`);
    return null;
  }
  const all = days(root);
  for (const old of all.slice(0, Math.max(0, all.length - COPIES_KEPT))) rmSync(join(root, old), { recursive: true, force: true });
  service.audit("ops.safety-copy", `Saved today's safety copy in ${target}`);
  return target;
}

/** Takes a deleted chat out of every copy. A copy that cannot be cleaned is removed. */
export function forgetInCopies(dataDir: string, sessionId: string): void {
  const root = copiesDir(dataDir);
  const backups = join(dataDir, "backups");
  const byHand = existsSync(backups) ? readdirSync(backups).filter((name) => /^faraday-.*\.db$/.test(name)) : [];
  const copies = [
    ...days(root).map((day) => ({ path: join(root, day, "faraday.db"), remove: join(root, day) })),
    ...byHand.map((name) => ({ path: join(backups, name), remove: join(backups, name) })),
  ];
  for (const { path, remove } of copies) {
    let store: Store | undefined;
    try {
      store = new Store(path);
      store.deleteSession(sessionId);
      // Rewrites the file, so the deleted text is not left in its free space.
      store.db.exec("PRAGMA journal_mode = DELETE; VACUUM");
      store.close();
    } catch {
      try {
        store?.close();
      } catch {
        // It never opened.
      }
      rmSync(remove, { recursive: true, force: true });
    }
  }
}

/** Looks a minute after the start and then hourly, so a computer left on still gets one copy each day. */
export function startSafetyCopies(service: FaradayService): { stop: () => void } {
  const run = () => {
    try {
      makeDailyCopy(service);
    } catch {
      // A copy must never stop Faraday.
    }
  };
  const first = setTimeout(run, FIRST_CHECK_MS);
  const again = setInterval(run, CHECK_EVERY_MS);
  first.unref();
  again.unref();
  return {
    stop: () => {
      clearTimeout(first);
      clearInterval(again);
    },
  };
}

// The suggestions database: <dataDir>/suggestions.db, separate from the ledger. One row per idea, and a small meta
// table for the last scan, switched-off sources and the confirmed facts flag.
import { DatabaseSync } from "node:sqlite";
import type { FileMemory, ReadFile } from "./documents.ts";
import type { Maker, Suggestion, SuggestionStatus } from "./types.ts";

type Row = Record<string, string | number | null>;
type Patch = Partial<Omit<Suggestion, "id" | "createdAt" | "factKeys" | "facts">>;

const COLUMNS: Record<keyof Patch, string> = {
  topic: "topic", area: "area", title: "title", why: "why", offer: "offer", maker: "maker", project: "project", score: "score",
  autoDraft: "auto_draft", status: "status", note: "note", draftDir: "draft_dir", sessionId: "session_id", snoozedUntil: "snoozed_until", updatedAt: "updated_at",
};

const text = (value: string | number | null): string | null => (value === null ? null : String(value));

function toSuggestion(row: Row): Suggestion {
  return {
    id: String(row.id), topic: String(row.topic), area: String(row.area), title: String(row.title), why: String(row.why), offer: String(row.offer),
    maker: row.maker as Maker, project: text(row.project), factKeys: JSON.parse(String(row.fact_keys)) as string[], facts: JSON.parse(String(row.facts)) as string[],
    score: Number(row.score), autoDraft: Number(row.auto_draft) === 1, status: row.status as SuggestionStatus, note: String(row.note),
    draftDir: text(row.draft_dir), sessionId: text(row.session_id), createdAt: Number(row.created_at),
    snoozedUntil: row.snoozed_until === null ? null : Number(row.snoozed_until), updatedAt: Number(row.updated_at),
  };
}

export class SuggestionStore {
  readonly db: DatabaseSync;

  constructor(dbPath: string) {
    this.db = new DatabaseSync(dbPath);
    this.db.exec("PRAGMA busy_timeout = 3000");
    this.db.exec("PRAGMA journal_mode = WAL");
    this.db.exec(`
      CREATE TABLE IF NOT EXISTS ideas (
        id TEXT PRIMARY KEY, topic TEXT NOT NULL, area TEXT NOT NULL, title TEXT NOT NULL, why TEXT NOT NULL, offer TEXT NOT NULL,
        maker TEXT NOT NULL, project TEXT, fact_keys TEXT NOT NULL, facts TEXT NOT NULL, score REAL NOT NULL, auto_draft INTEGER NOT NULL,
        status TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', draft_dir TEXT, session_id TEXT,
        created_at INTEGER NOT NULL, snoozed_until INTEGER, updated_at INTEGER NOT NULL
      );
      CREATE TABLE IF NOT EXISTS files_read (path TEXT PRIMARY KEY, mtime INTEGER NOT NULL, size INTEGER NOT NULL, open TEXT NOT NULL, read_at INTEGER NOT NULL);
      CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    `);
  }

  list(): Suggestion[] {
    return (this.db.prepare("SELECT * FROM ideas ORDER BY created_at, score DESC, id").all() as unknown as Row[]).map(toSuggestion);
  }

  get(id: string): Suggestion | null {
    const row = this.db.prepare("SELECT * FROM ideas WHERE id = ?").get(id) as Row | undefined;
    return row ? toSuggestion(row) : null;
  }

  add(s: Suggestion): void {
    this.db
      .prepare(
        `INSERT INTO ideas (id, topic, area, title, why, offer, maker, project, fact_keys, facts, score, auto_draft, status, note,
           draft_dir, session_id, created_at, snoozed_until, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      )
      .run(
        s.id, s.topic, s.area, s.title, s.why, s.offer, s.maker, s.project, JSON.stringify(s.factKeys), JSON.stringify(s.facts), s.score, s.autoDraft ? 1 : 0,
        s.status, s.note, s.draftDir, s.sessionId, s.createdAt, s.snoozedUntil, s.updatedAt,
      );
  }

  /** Changes the listed fields of one idea and returns the new row. Throws when the id is unknown. */
  update(id: string, patch: Patch): Suggestion {
    const keys = (Object.keys(patch) as Array<keyof Patch>).filter((k) => patch[k] !== undefined);
    if (keys.length > 0) {
      const values = keys.map((k) => (typeof patch[k] === "boolean" ? Number(patch[k]) : (patch[k] as string | number | null)));
      this.db.prepare(`UPDATE ideas SET ${keys.map((k) => `${COLUMNS[k]} = ?`).join(", ")} WHERE id = ?`).run(...values, id);
    }
    const current = this.get(id);
    if (!current) throw new Error(`no suggestion ${id}`);
    return current;
  }

  /** One conditional update, so two presses cannot start two drafts. Null when the idea was not in one of `from`. */
  claim(id: string, from: SuggestionStatus[]): Suggestion | null {
    const marks = from.map(() => "?").join(", ");
    const result = this.db.prepare(`UPDATE ideas SET status = 'drafting', note = '', updated_at = ? WHERE id = ? AND status IN (${marks})`).run(Date.now(), id, ...from);
    return Number(result.changes) === 0 ? null : this.get(id);
  }

  /** What was noticed in the owner's files: one sentence each, never their text. */
  readonly files: FileMemory = {
    list: () => (this.db.prepare("SELECT path, mtime, size, open, read_at AS readAt FROM files_read").all() as unknown as ReadFile[]).map((row) => ({ ...row })),
    save: (f) => void this.db.prepare("INSERT OR REPLACE INTO files_read (path, mtime, size, open, read_at) VALUES (?, ?, ?, ?, ?)").run(f.path, f.mtime, f.size, f.open, f.readAt),
    forget: (paths) => { for (const path of paths) this.db.prepare("DELETE FROM files_read WHERE path = ?").run(path); },
  };

  getMeta(key: string): string | null {
    const row = this.db.prepare("SELECT value FROM meta WHERE key = ?").get(key) as { value: string } | undefined;
    return row ? row.value : null;
  }

  setMeta(key: string, value: string): void {
    this.db.prepare("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value").run(key, value);
  }

  /** A stored JSON value, or the fallback when there is none or it cannot be read. */
  readJson<T>(key: string, fallback: T): T {
    const raw = this.getMeta(key);
    if (raw === null) return fallback;
    try {
      return JSON.parse(raw) as T;
    } catch {
      return fallback;
    }
  }

  close(): void {
    this.db.close();
  }
}

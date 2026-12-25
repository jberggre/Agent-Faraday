// SQLite event store and projections. One writer, WAL, append-only events.

import { rankFacts } from "./remember.ts";
import { mkdirSync, realpathSync } from "node:fs";
import { dirname, join, sep } from "node:path";
import { DatabaseSync } from "node:sqlite";
import type {
  Approval,
  BenchmarkReport,
  OwnerQuestion,
  ApprovalDecision,
  Artifact,
  AuditEntry,
  CheckRecord,
  Checkpoint,
  ConnectorRecord,
  DeviceRecord,
  EventType,
  Fact,
  FaradayEvent,
  Grant,
  HandoffRecord,
  JobRecord,
  JobSchedule,
  KnowledgeDoc,
  LaneRecord,
  MetricEntry,
  OutboxDraft,
  PackRecord,
  Passport,
  RunnerRecord,
  RunRecord,
  RunStatus,
  SessionRecord,
  SkillRecord,
  Workspace,
  WrappedAppGrant,
  WrappedAppReceipt,
  ModelFitRecord,
  ModelBenchRecord,
} from "@faraday/protocol";
import { nowUnix } from "@faraday/protocol";

type Row = Record<string, unknown>;

export const INTERRUPTED_RUN_MESSAGE = "The daemon stopped while this run was in progress. Check the work and send the request again.";
export const INTERRUPTED_LANE_MESSAGE = "The daemon stopped while this helper task was in progress. Start the task again if it is still needed.";

export class Store {
  readonly db: DatabaseSync;

  /** True when the settings make a project private, whatever its own switch says: a listed path, or a damaged
   *  settings file, which makes every project private. */
  ruledPrivate: (name: string, path: string) => boolean = () => false;

  constructor(filePath: string) {
    if (filePath !== ":memory:") mkdirSync(dirname(filePath), { recursive: true });
    this.db = new DatabaseSync(filePath);
    this.db.exec("PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON; PRAGMA busy_timeout = 5000; PRAGMA secure_delete = ON;");
    this.migrate();
  }

  close(): void {
    this.db.close();
  }

  private migrate(): void {
    this.db.exec(`
      CREATE TABLE IF NOT EXISTS workspaces (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
        is_git INTEGER NOT NULL DEFAULT 0, private INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL
      );
      CREATE TABLE IF NOT EXISTS sessions (
        id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, title TEXT NOT NULL,
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, last_message TEXT, turn_count INTEGER NOT NULL DEFAULT 0
      );
      CREATE TABLE IF NOT EXISTS events (
        session_id TEXT NOT NULL, seq INTEGER NOT NULL, run_id TEXT, type TEXT NOT NULL,
        at INTEGER NOT NULL, schema_version INTEGER NOT NULL DEFAULT 1, data TEXT NOT NULL,
        PRIMARY KEY (session_id, seq)
      );
      CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, workspace_id TEXT NOT NULL, status TEXT NOT NULL,
        mode TEXT NOT NULL, access TEXT NOT NULL, route TEXT NOT NULL, model TEXT NOT NULL, prompt TEXT NOT NULL,
        started_at INTEGER NOT NULL, finished_at INTEGER, error TEXT
      );
      CREATE TABLE IF NOT EXISTS artifacts (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, run_id TEXT, kind TEXT NOT NULL, title TEXT NOT NULL,
        body TEXT NOT NULL, turn INTEGER, created_at INTEGER NOT NULL
      );
      CREATE TABLE IF NOT EXISTS checks (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL, session_id TEXT NOT NULL, name TEXT NOT NULL, command TEXT NOT NULL,
        passed INTEGER NOT NULL, output TEXT NOT NULL, duration_ms INTEGER NOT NULL, created_at INTEGER NOT NULL
      );
      CREATE TABLE IF NOT EXISTS checkpoints (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL, session_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
        path TEXT NOT NULL, existed INTEGER NOT NULL, before TEXT, after TEXT, created_at INTEGER NOT NULL, reverted_at INTEGER
      );
      CREATE TABLE IF NOT EXISTS approvals (
        id TEXT PRIMARY KEY, session_id TEXT, run_id TEXT, action_json TEXT NOT NULL, status TEXT NOT NULL,
        decision TEXT, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, decided_at INTEGER
      );
      CREATE TABLE IF NOT EXISTS grants (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, tool TEXT NOT NULL, scope TEXT NOT NULL, session_id TEXT,
        workspace_id TEXT, created_at INTEGER NOT NULL, expires_at INTEGER
      );
      CREATE TABLE IF NOT EXISTS audit (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, kind TEXT NOT NULL, summary TEXT NOT NULL,
        session_id TEXT, run_id TEXT, data TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS facts (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, workspace_id TEXT, text TEXT NOT NULL, source TEXT NOT NULL,
        confidence REAL NOT NULL, privacy TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER
      );
      CREATE TABLE IF NOT EXISTS knowledge (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, source TEXT NOT NULL, created_at INTEGER NOT NULL
      );
      CREATE TABLE IF NOT EXISTS skills (
        id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, description TEXT NOT NULL, body TEXT NOT NULL,
        origin TEXT NOT NULL, status TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
        enabled INTEGER NOT NULL DEFAULT 1, auto_load INTEGER NOT NULL DEFAULT 1, applies_json TEXT,
        last_used_at INTEGER, created_at INTEGER NOT NULL
      );
      CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, prompt TEXT NOT NULL, workspace_id TEXT, schedule_json TEXT NOT NULL,
        access TEXT NOT NULL, route TEXT NOT NULL, mode TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
        created_at INTEGER NOT NULL, next_run_at INTEGER, last_run_at INTEGER, last_status TEXT, last_session_id TEXT
      );
      CREATE TABLE IF NOT EXISTS outbox (
        id TEXT PRIMARY KEY, to_addr TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
        status TEXT NOT NULL, created_at INTEGER NOT NULL, sent_at INTEGER
      );
      CREATE TABLE IF NOT EXISTS metrics (
        id TEXT PRIMARY KEY, at INTEGER NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
        tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
        cost_usd REAL NOT NULL DEFAULT 0, duration_ms INTEGER NOT NULL DEFAULT 0, meta_json TEXT
      );
      CREATE TABLE IF NOT EXISTS fence_receipts (
        id TEXT PRIMARY KEY, at INTEGER NOT NULL, target TEXT NOT NULL, summary TEXT NOT NULL,
        findings_json TEXT NOT NULL, reason TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS questions (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, run_id TEXT, question TEXT NOT NULL,
        options_json TEXT, status TEXT NOT NULL, answer TEXT, created_at INTEGER NOT NULL, answered_at INTEGER
      );
      CREATE TABLE IF NOT EXISTS connection_checks (
        id TEXT PRIMARY KEY, ok INTEGER NOT NULL, at INTEGER NOT NULL, note TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS benchmarks (
        id TEXT PRIMARY KEY, at INTEGER NOT NULL, model TEXT NOT NULL, model_kind TEXT NOT NULL, report_json TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS runners (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, objective TEXT NOT NULL,
        workspace_id TEXT NOT NULL, mode TEXT NOT NULL, access TEXT NOT NULL, route TEXT NOT NULL,
        skills_json TEXT NOT NULL, helper_id TEXT, status TEXT NOT NULL, max_turns INTEGER NOT NULL,
        max_minutes INTEGER NOT NULL, checkin_seconds INTEGER NOT NULL, max_iterations INTEGER NOT NULL,
        exit_condition TEXT, schedule_json TEXT, next_run_at INTEGER, budget_tokens INTEGER, budget_usd REAL, turns INTEGER NOT NULL DEFAULT 0,
        iterations INTEGER NOT NULL DEFAULT 0, session_id TEXT, last_run_id TEXT, last_error TEXT,
        stop_reason TEXT, progress_json TEXT NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
        started_at INTEGER, finished_at INTEGER, next_checkin_at INTEGER, last_checkin_at INTEGER
      );
      CREATE TABLE IF NOT EXISTS lanes (
        id TEXT PRIMARY KEY, helper_id TEXT NOT NULL, helper_name TEXT NOT NULL, title TEXT NOT NULL,
        prompt TEXT NOT NULL, mode TEXT NOT NULL, workspace_id TEXT NOT NULL, status TEXT NOT NULL,
        output TEXT NOT NULL, changed_files_json TEXT NOT NULL, diff TEXT NOT NULL, skipped_json TEXT NOT NULL,
        worktree_path TEXT, changes_json TEXT, duration_ms INTEGER NOT NULL DEFAULT 0, tokens INTEGER NOT NULL DEFAULT 0,
        cost_usd REAL NOT NULL DEFAULT 0, error TEXT, created_at INTEGER NOT NULL, finished_at INTEGER,
        merged_at INTEGER, rejected_at INTEGER, receipt TEXT
      );
      CREATE TABLE IF NOT EXISTS wrapped_app_grants (
        id TEXT PRIMARY KEY, app_id TEXT NOT NULL, actions_json TEXT NOT NULL, created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL, revoked_at INTEGER
      );
      CREATE TABLE IF NOT EXISTS wrapped_app_receipts (
        id TEXT PRIMARY KEY, app_id TEXT NOT NULL, action TEXT NOT NULL, at INTEGER NOT NULL,
        summary TEXT NOT NULL, approved INTEGER NOT NULL, result TEXT NOT NULL, canary INTEGER NOT NULL DEFAULT 0
      );
      CREATE TABLE IF NOT EXISTS handoffs (
        id TEXT PRIMARY KEY, app_id TEXT NOT NULL, kind TEXT NOT NULL, url TEXT, command TEXT,
        status TEXT NOT NULL, output TEXT NOT NULL, created_at INTEGER NOT NULL, closed_at INTEGER, note TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS model_fit (
        digest TEXT PRIMARY KEY, fit TEXT NOT NULL, detail TEXT NOT NULL, at INTEGER NOT NULL
      );
      CREATE TABLE IF NOT EXISTS model_bench (
        digest TEXT NOT NULL, mode TEXT NOT NULL, task_id TEXT NOT NULL, run_index INTEGER NOT NULL,
        model TEXT NOT NULL, category TEXT NOT NULL, passed INTEGER NOT NULL, seconds REAL NOT NULL,
        tokens_per_sec REAL, detail TEXT NOT NULL, at INTEGER NOT NULL,
        PRIMARY KEY (digest, mode, task_id, run_index)
      );
    `);
    // Earlier versions kept the start of each blocked text.
    this.db.exec("UPDATE fence_receipts SET summary = '' WHERE summary <> ''");
    // Set when the owner takes a project off the list. Its chats and files stay.
    if (!this.all<{ name: string }>("PRAGMA table_info(workspaces)").some((c) => c.name === "removed_at")) this.db.exec("ALTER TABLE workspaces ADD COLUMN removed_at INTEGER");
    const skillCols = this.all<{ name: string }>("PRAGMA table_info(skills)");
    const names = new Set(skillCols.map((c) => c.name));
    if (!names.has("enabled")) this.db.exec("ALTER TABLE skills ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1");
    if (!names.has("auto_load")) this.db.exec("ALTER TABLE skills ADD COLUMN auto_load INTEGER NOT NULL DEFAULT 1");
    if (!names.has("applies_json")) this.db.exec("ALTER TABLE skills ADD COLUMN applies_json TEXT");
    const laneCols = this.all<{ name: string }>("PRAGMA table_info(lanes)");
    const laneNames = new Set(laneCols.map((c) => c.name));
    if (!laneNames.has("tokens")) this.db.exec("ALTER TABLE lanes ADD COLUMN tokens INTEGER NOT NULL DEFAULT 0");
    if (!laneNames.has("cost_usd")) this.db.exec("ALTER TABLE lanes ADD COLUMN cost_usd REAL NOT NULL DEFAULT 0");
    if (!this.all<{ name: string }>("PRAGMA table_info(jobs)").some((c) => c.name === "kind")) this.db.exec("ALTER TABLE jobs ADD COLUMN kind TEXT");
    const benchCols = new Set(this.all<{ name: string }>("PRAGMA table_info(model_bench)").map((c) => c.name));
    if (!benchCols.has("status")) this.db.exec("ALTER TABLE model_bench ADD COLUMN status TEXT NOT NULL DEFAULT 'ok'");
    // Window folder, so a closed window can be reopened in the same folder after a restart.
    const handoffCols = new Set(this.all<{ name: string }>("PRAGMA table_info(handoffs)").map((c) => c.name));
    if (!handoffCols.has("cwd")) this.db.exec("ALTER TABLE handoffs ADD COLUMN cwd TEXT");
  }

  // -------------------------------------------------------------------------
  // Connection checks (last result per connection, kept across restarts)

  saveConnectionCheck(id: string, result: { ok: boolean; at: number; note: string }): void {
    this.exec(
      "INSERT INTO connection_checks (id, ok, at, note) VALUES (?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET ok = excluded.ok, at = excluded.at, note = excluded.note",
      id,
      result.ok ? 1 : 0,
      result.at,
      result.note,
    );
  }

  loadConnectionChecks(): Record<string, { ok: boolean; at: number; note: string }> {
    const out: Record<string, { ok: boolean; at: number; note: string }> = {};
    for (const row of this.all<Row>("SELECT id, ok, at, note FROM connection_checks")) {
      out[String(row.id)] = { ok: Number(row.ok) === 1, at: Number(row.at), note: String(row.note) };
    }
    return out;
  }

  /** Rewrites what was saved about helpers before sign-in addresses were cut out of it. */
  cleanHelperText(clean: (text: string) => string): void {
    // Saved records are cleaned value by value: cleaning the JSON text itself could eat its quotes and braces.
    const cleanJson = (text: string): string => {
      try {
        const before = JSON.parse(text) as unknown;
        const after = JSON.stringify(before, (_key, value) => (typeof value === "string" ? clean(value) : value));
        return after === JSON.stringify(before) ? text : after;
      } catch {
        return clean(text);
      }
    };
    for (const [id, check] of Object.entries(this.loadConnectionChecks())) {
      if (clean(check.note) !== check.note) this.saveConnectionCheck(id, { ...check, note: clean(check.note) });
    }
    for (const row of this.all<Row>("SELECT seq, summary, data FROM audit WHERE kind LIKE 'helper.%' OR kind LIKE 'connection.%'")) {
      const [summary, data] = [String(row.summary), String(row.data)];
      if (clean(summary) !== summary || cleanJson(data) !== data) this.exec("UPDATE audit SET summary = ?, data = ? WHERE seq = ?", clean(summary), cleanJson(data), Number(row.seq));
    }
    const passports = this.getMeta("passports");
    if (passports && cleanJson(passports) !== passports) this.setMeta("passports", cleanJson(passports));
  }

  private all<T>(sql: string, ...params: Array<string | number | null>): T[] {
    return this.db.prepare(sql).all(...params) as unknown as T[];
  }

  private one<T>(sql: string, ...params: Array<string | number | null>): T | undefined {
    return this.db.prepare(sql).get(...params) as unknown as T | undefined;
  }

  private exec(sql: string, ...params: Array<string | number | null>): void {
    this.db.prepare(sql).run(...params);
  }

  // -------------------------------------------------------------------------
  // Workspaces

  addWorkspace(workspace: Workspace): Workspace {
    const existing = this.getWorkspaceByPath(workspace.path);
    if (existing) return existing;
    this.exec(
      "INSERT INTO workspaces (id, name, path, is_git, private, created_at) VALUES (?, ?, ?, ?, ?, ?)",
      workspace.id,
      workspace.name,
      workspace.path,
      workspace.isGit ? 1 : 0,
      workspace.private ? 1 : 0,
      workspace.createdAt,
    );
    return workspace;
  }

  private workspaceFrom(row: Row): Workspace {
    const workspace = mapWorkspace(row);
    return this.ruledPrivate(workspace.name, workspace.path) || this.holdsPrivate(workspace.path) ? { ...workspace, private: true } : workspace;
  }

  /** A folder with a private project inside it is private too: its tools, commands and helpers reach that one. */
  private holdsPrivate(path: string): boolean {
    const real = (folder: string): string => {
      try {
        return realpathSync(folder);
      } catch {
        return folder;
      }
    };
    const inside = join(real(path), sep);
    const others = this.all<{ name: string; path: string; private: number }>("SELECT name, path, private FROM workspaces WHERE removed_at IS NULL");
    return others.some((other) => (other.private === 1 || this.ruledPrivate(other.name, other.path)) && real(other.path).startsWith(inside));
  }

  getWorkspace(id: string): Workspace | undefined {
    const row = this.one<Row>("SELECT * FROM workspaces WHERE id = ?", id);
    return row ? this.workspaceFrom(row) : undefined;
  }

  getWorkspaceByPath(path: string): Workspace | undefined {
    const row = this.one<Row>("SELECT * FROM workspaces WHERE path = ?", path);
    return row ? this.workspaceFrom(row) : undefined;
  }

  /** True once the owner has had any workspace or chat, including ones taken off the list. */
  hasHistory(): boolean {
    return this.all<Row>("SELECT id FROM workspaces UNION ALL SELECT id FROM sessions LIMIT 1").length > 0;
  }

  listWorkspaces(): Workspace[] {
    return this.all<Row>("SELECT * FROM workspaces WHERE removed_at IS NULL ORDER BY created_at ASC").map((row) => this.workspaceFrom(row));
  }

  /** Takes a project off the list, or puts it back. Nothing else about it changes. */
  setWorkspaceRemoved(id: string, at: number | null): void {
    this.exec("UPDATE workspaces SET removed_at = ? WHERE id = ?", at, id);
  }

  setWorkspacePrivate(id: string, flag: boolean): Workspace | undefined {
    this.exec("UPDATE workspaces SET private = ? WHERE id = ?", flag ? 1 : 0, id);
    return this.getWorkspace(id);
  }

  // -------------------------------------------------------------------------
  // Sessions and events

  createSession(session: SessionRecord): SessionRecord {
    this.exec(
      "INSERT INTO sessions (id, workspace_id, title, created_at, updated_at, last_message, turn_count) VALUES (?, ?, ?, ?, ?, ?, 0)",
      session.id,
      session.workspaceId,
      session.title,
      session.createdAt,
      session.updatedAt,
      session.lastMessage ?? null,
    );
    return session;
  }

  /** Removes a chat and everything recorded in it, its audit rows included, which carry goals and file names. */
  deleteSession(id: string): void {
    this.db.exec("BEGIN IMMEDIATE");
    try {
      for (const table of ["events", "runs", "artifacts", "checks", "checkpoints", "approvals", "questions", "grants", "audit"]) this.exec(`DELETE FROM ${table} WHERE session_id = ?`, id);
      this.exec("DELETE FROM sessions WHERE id = ?", id);
      this.db.exec("COMMIT");
    } catch (error) {
      this.db.exec("ROLLBACK");
      throw error;
    }
  }

  /** Rewrites the database and empties its log, so deleted text is in neither. False if something else held it open. */
  scrub(): boolean {
    try {
      this.db.exec("VACUUM");
      return (this.db.prepare("PRAGMA wal_checkpoint(TRUNCATE)").get() as { busy?: number }).busy === 0;
    } catch {
      return false;
    }
  }

  /**
   * Deletes a session only while it is still empty: no turn, run, artifact, check, approval, question or checkpoint,
   * and no event other than its own "session.created" marker. Checked and deleted in one transaction.
   */
  deleteEmptySession(id: string): "missing" | "not-empty" | "deleted" {
    this.db.exec("BEGIN IMMEDIATE");
    try {
      const exists = this.one<{ n: number }>("SELECT COUNT(*) AS n FROM sessions WHERE id = ?", id);
      if (!exists || exists.n === 0) {
        this.db.exec("COMMIT");
        return "missing";
      }
      const used = (sql: string): boolean => (this.one<{ n: number }>(sql, id)?.n ?? 0) > 0;
      const notEmpty =
        used("SELECT COUNT(*) AS n FROM sessions WHERE id = ? AND turn_count > 0") ||
        used("SELECT COUNT(*) AS n FROM runs WHERE session_id = ?") ||
        used("SELECT COUNT(*) AS n FROM artifacts WHERE session_id = ?") ||
        used("SELECT COUNT(*) AS n FROM checks WHERE session_id = ?") ||
        used("SELECT COUNT(*) AS n FROM checkpoints WHERE session_id = ?") ||
        used("SELECT COUNT(*) AS n FROM approvals WHERE session_id = ?") ||
        used("SELECT COUNT(*) AS n FROM questions WHERE session_id = ?") ||
        used("SELECT COUNT(*) AS n FROM events WHERE session_id = ? AND type <> 'session.created'");
      if (notEmpty) {
        this.db.exec("COMMIT");
        return "not-empty";
      }
      this.exec("DELETE FROM events WHERE session_id = ?", id);
      this.exec("DELETE FROM sessions WHERE id = ?", id);
      this.db.exec("COMMIT");
      return "deleted";
    } catch (error) {
      this.db.exec("ROLLBACK");
      throw error;
    }
  }

  getSession(id: string): SessionRecord | undefined {
    const row = this.one<Row>("SELECT * FROM sessions WHERE id = ?", id);
    return row ? mapSession(row) : undefined;
  }

  listSessions(limit = 60): SessionRecord[] {
    return this.all<Row>("SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ?", limit).map(mapSession);
  }

  /** Sessions still holding the default title, with the prompt of their first turn when one exists. */
  untitledSessionsWithFirstPrompt(defaultTitle: string): Array<{ id: string; prompt: string }> {
    return this.all<Row>(
      `SELECT s.id AS id, (SELECT e.data FROM events e WHERE e.session_id = s.id AND e.type = 'turn.started'
         ORDER BY e.seq ASC LIMIT 1) AS data
       FROM sessions s WHERE s.title = ?`,
      defaultTitle,
    ).flatMap((row) => {
      try {
        const prompt = (JSON.parse(str(row.data) || "{}") as { prompt?: unknown }).prompt;
        return typeof prompt === "string" && prompt.trim() ? [{ id: str(row.id), prompt }] : [];
      } catch {
        return [];
      }
    });
  }

  /** Sets a title without moving the session in the sidebar order. */
  setSessionTitleQuietly(id: string, title: string): void {
    this.exec("UPDATE sessions SET title = ? WHERE id = ?", title, id);
  }

  updateSession(id: string, patch: { title?: string; lastMessage?: string; bumpTurn?: boolean }): void {
    const now = nowUnix();
    if (patch.title !== undefined) this.exec("UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?", patch.title, now, id);
    if (patch.lastMessage !== undefined) {
      this.exec("UPDATE sessions SET last_message = ?, updated_at = ? WHERE id = ?", patch.lastMessage, now, id);
    }
    if (patch.bumpTurn) {
      this.exec("UPDATE sessions SET turn_count = turn_count + 1, updated_at = ? WHERE id = ?", now, id);
    } else {
      this.exec("UPDATE sessions SET updated_at = ? WHERE id = ?", now, id);
    }
  }

  appendEvent(sessionId: string, runId: string | undefined, type: EventType, data: Record<string, unknown>): FaradayEvent {
    this.db.exec("BEGIN IMMEDIATE");
    try {
      const row = this.one<{ next_seq: number }>(
        "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM events WHERE session_id = ?",
        sessionId,
      );
      const seq = row?.next_seq ?? 1;
      const at = nowUnix();
      this.exec(
        "INSERT INTO events (session_id, seq, run_id, type, at, schema_version, data) VALUES (?, ?, ?, ?, ?, 1, ?)",
        sessionId,
        seq,
        runId ?? null,
        type,
        at,
        JSON.stringify(data),
      );
      this.exec("UPDATE sessions SET updated_at = ? WHERE id = ?", at, sessionId);
      this.db.exec("COMMIT");
      return { seq, sessionId, runId, type, at, schemaVersion: 1, data };
    } catch (error) {
      this.db.exec("ROLLBACK");
      throw error;
    }
  }

  listEvents(sessionId: string, sinceSeq = 0): FaradayEvent[] {
    return this.all<Row>(
      "SELECT * FROM events WHERE session_id = ? AND seq > ? ORDER BY seq ASC",
      sessionId,
      sinceSeq,
    ).map(mapEvent);
  }

  recentEvents(limit = 250): FaradayEvent[] {
    return this.all<Row>("SELECT * FROM events ORDER BY at DESC, seq DESC LIMIT ?", limit).map(mapEvent).reverse();
  }

  // -------------------------------------------------------------------------
  // Runs

  createRun(run: RunRecord): RunRecord {
    this.exec(
      "INSERT INTO runs (id, session_id, workspace_id, status, mode, access, route, model, prompt, started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
      run.id,
      run.sessionId,
      run.workspaceId,
      run.status,
      run.mode,
      run.access,
      run.route,
      run.model,
      run.prompt,
      run.startedAt,
    );
    return run;
  }

  updateRun(id: string, patch: { status?: RunStatus; finishedAt?: number; error?: string; model?: string }): void {
    if (patch.status !== undefined) this.exec("UPDATE runs SET status = ? WHERE id = ?", patch.status, id);
    if (patch.finishedAt !== undefined) this.exec("UPDATE runs SET finished_at = ? WHERE id = ?", patch.finishedAt, id);
    if (patch.error !== undefined) this.exec("UPDATE runs SET error = ? WHERE id = ?", patch.error, id);
    if (patch.model !== undefined) this.exec("UPDATE runs SET model = ? WHERE id = ?", patch.model, id);
  }

  getRun(id: string): RunRecord | undefined {
    const row = this.one<Row>("SELECT * FROM runs WHERE id = ?", id);
    return row ? mapRun(row) : undefined;
  }

  listRuns(limit = 50): RunRecord[] {
    return this.all<Row>("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", limit).map(mapRun);
  }

  listSessionRuns(sessionId: string): RunRecord[] {
    return this.all<Row>("SELECT * FROM runs WHERE session_id = ? ORDER BY started_at ASC", sessionId).map(mapRun);
  }

  /** Marks runs left open by a crash or stop as failed. Returns them so the caller can close out their chats. */
  recoverInterruptedRuns(): Array<{ id: string; sessionId: string }> {
    const now = nowUnix();
    const rows = this.all<{ id: string; session_id: string }>("SELECT id, session_id FROM runs WHERE status NOT IN ('done','failed','cancelled')");
    for (const row of rows) {
      this.exec(
        "UPDATE runs SET status = 'failed', error = ?, finished_at = ? WHERE id = ?",
        INTERRUPTED_RUN_MESSAGE,
        now,
        row.id,
      );
      this.exec("UPDATE approvals SET status = 'expired', decided_at = ? WHERE run_id = ? AND status = 'pending'", now, row.id);
      this.exec("UPDATE questions SET status = 'cancelled' WHERE run_id = ? AND status = 'pending'", row.id);
    }
    return rows.map((row) => ({ id: row.id, sessionId: row.session_id }));
  }

  /** Helper lanes still queued or running when the daemon stopped. They would otherwise hold the helper concurrency cap. */
  recoverInterruptedLanes(): number {
    const rows = this.all<{ id: string }>("SELECT id FROM lanes WHERE status IN ('queued','running')");
    for (const row of rows) {
      this.exec(
        "UPDATE lanes SET status = 'failed', error = ?, finished_at = ? WHERE id = ?",
        INTERRUPTED_LANE_MESSAGE,
        nowUnix(),
        row.id,
      );
    }
    return rows.length;
  }

  // -------------------------------------------------------------------------
  // Artifacts, checks and checkpoints

  addArtifact(artifact: Artifact): Artifact {
    this.exec(
      "INSERT INTO artifacts (id, session_id, run_id, kind, title, body, turn, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
      artifact.id,
      artifact.sessionId,
      artifact.runId ?? null,
      artifact.kind,
      artifact.title,
      artifact.body,
      artifact.turn ?? null,
      artifact.createdAt,
    );
    return artifact;
  }

  listArtifacts(sessionId?: string, limit = 100): Artifact[] {
    const rows = sessionId
      ? this.all<Row>("SELECT * FROM artifacts WHERE session_id = ? ORDER BY created_at ASC LIMIT ?", sessionId, limit)
      : this.all<Row>("SELECT * FROM artifacts ORDER BY created_at DESC LIMIT ?", limit);
    return rows.map(mapArtifact);
  }

  addCheck(check: CheckRecord): CheckRecord {
    this.exec(
      "INSERT INTO checks (id, run_id, session_id, name, command, passed, output, duration_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
      check.id,
      check.runId,
      check.sessionId,
      check.name,
      check.command,
      check.passed ? 1 : 0,
      check.output,
      check.durationMs,
      check.createdAt,
    );
    return check;
  }

  listChecks(sessionId?: string, limit = 100): CheckRecord[] {
    const rows = sessionId
      ? this.all<Row>("SELECT * FROM checks WHERE session_id = ? ORDER BY created_at ASC LIMIT ?", sessionId, limit)
      : this.all<Row>("SELECT * FROM checks ORDER BY created_at DESC LIMIT ?", limit);
    return rows.map(mapCheck);
  }

  addCheckpoint(checkpoint: Checkpoint): Checkpoint {
    this.exec(
      "INSERT INTO checkpoints (id, run_id, session_id, workspace_id, path, existed, before, after, created_at, reverted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
      checkpoint.id,
      checkpoint.runId,
      checkpoint.sessionId,
      checkpoint.workspaceId,
      checkpoint.path,
      checkpoint.existed ? 1 : 0,
      checkpoint.before,
      checkpoint.after,
      checkpoint.createdAt,
      checkpoint.revertedAt ?? null,
    );
    return checkpoint;
  }

  listRunCheckpoints(runId: string): Checkpoint[] {
    return this.all<Row>("SELECT * FROM checkpoints WHERE run_id = ? AND reverted_at IS NULL ORDER BY created_at DESC, rowid DESC", runId).map(mapCheckpoint);
  }

  markCheckpointReverted(id: string): void {
    this.exec("UPDATE checkpoints SET reverted_at = ? WHERE id = ?", nowUnix(), id);
  }

  // -------------------------------------------------------------------------
  // Approvals and grants

  createApproval(approval: Approval): Approval {
    this.exec(
      "INSERT INTO approvals (id, session_id, run_id, action_json, status, decision, created_at, expires_at, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
      approval.id,
      approval.sessionId ?? null,
      approval.runId ?? null,
      JSON.stringify(approval.action),
      approval.status,
      approval.decision ?? null,
      approval.createdAt,
      approval.expiresAt,
      approval.decidedAt ?? null,
    );
    return approval;
  }

  getApproval(id: string): Approval | undefined {
    const row = this.one<Row>("SELECT * FROM approvals WHERE id = ?", id);
    return row ? mapApproval(row) : undefined;
  }

  listApprovals(status?: Approval["status"], limit = 100): Approval[] {
    const rows = status
      ? this.all<Row>("SELECT * FROM approvals WHERE status = ? ORDER BY created_at DESC LIMIT ?", status, limit)
      : this.all<Row>("SELECT * FROM approvals ORDER BY created_at DESC LIMIT ?", limit);
    return rows.map(mapApproval);
  }

  decideApproval(id: string, status: "approved" | "denied" | "expired", decision?: ApprovalDecision): Approval | undefined {
    this.exec(
      "UPDATE approvals SET status = ?, decision = ?, decided_at = ? WHERE id = ?",
      status,
      decision ?? null,
      nowUnix(),
      id,
    );
    return this.getApproval(id);
  }

  expirePendingApprovals(): number {
    const now = nowUnix();
    const expired = this.all<{ id: string }>("SELECT id FROM approvals WHERE status = 'pending' AND expires_at < ?", now);
    for (const row of expired) this.decideApproval(row.id, "expired");
    return expired.length;
  }

  addGrant(grant: Grant): Grant {
    this.exec(
      "INSERT INTO grants (id, kind, tool, scope, session_id, workspace_id, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
      grant.id,
      grant.kind,
      grant.tool,
      grant.scope,
      grant.sessionId ?? null,
      grant.workspaceId ?? null,
      grant.createdAt,
      grant.expiresAt ?? null,
    );
    return grant;
  }

  listGrants(): Grant[] {
    return this.all<Row>("SELECT * FROM grants ORDER BY created_at DESC").map(mapGrant);
  }

  revokeGrant(id: string): void {
    this.exec("DELETE FROM grants WHERE id = ?", id);
  }

  // -------------------------------------------------------------------------
  // Audit, fence receipts and metrics

  appendAudit(kind: string, summary: string, options: { sessionId?: string; runId?: string; data?: Record<string, unknown> } = {}): AuditEntry {
    const at = nowUnix();
    this.exec(
      "INSERT INTO audit (at, kind, summary, session_id, run_id, data) VALUES (?, ?, ?, ?, ?, ?)",
      at,
      kind,
      summary,
      options.sessionId ?? null,
      options.runId ?? null,
      JSON.stringify(options.data ?? {}),
    );
    const row = this.one<Row>("SELECT * FROM audit ORDER BY seq DESC LIMIT 1");
    return row ? mapAudit(row) : { seq: 0, at, kind, summary, data: options.data ?? {} };
  }

  listAudit(limit = 120): AuditEntry[] {
    return this.all<Row>("SELECT * FROM audit ORDER BY seq DESC LIMIT ?", limit).map(mapAudit);
  }

  // A receipt says why, never what. It belongs to no chat, so blocked words in it would outlive the chat they came from.
  addFenceReceipt(id: string, target: string, findings: unknown, reason: string): void {
    this.exec(
      "INSERT INTO fence_receipts (id, at, target, summary, findings_json, reason) VALUES (?, ?, ?, ?, ?, ?)",
      id,
      nowUnix(),
      target,
      "",
      JSON.stringify(findings),
      reason,
    );
  }

  listFenceReceipts(limit = 60): Array<{ id: string; at: number; target: string; summary: string; findings: unknown; reason: string }> {
    return this.all<Row>("SELECT * FROM fence_receipts ORDER BY at DESC LIMIT ?", limit).map((row) => ({
      id: String(row.id),
      at: Number(row.at),
      target: String(row.target),
      summary: String(row.summary),
      findings: JSON.parse(String(row.findings_json)),
      reason: String(row.reason),
    }));
  }

  // Adds keys to one metric's meta and keeps the rest of it.
  mergeMetricMeta(id: string, patch: Record<string, unknown>): void {
    const row = this.all<Row>("SELECT meta_json FROM metrics WHERE id = ?", id)[0];
    if (!row) return;
    const meta = { ...parseJson<Record<string, unknown>>(row.meta_json, {}), ...patch };
    this.exec("UPDATE metrics SET meta_json = ? WHERE id = ?", JSON.stringify(meta), id);
  }

  addMetric(metric: MetricEntry): void {
    this.exec(
      "INSERT INTO metrics (id, at, kind, name, tokens_in, tokens_out, cost_usd, duration_ms, meta_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
      metric.id,
      metric.at,
      metric.kind,
      metric.name,
      metric.tokensIn,
      metric.tokensOut,
      metric.costUsd,
      metric.durationMs,
      JSON.stringify(metric.meta ?? {}),
    );
  }

  listMetrics(limit = 200): MetricEntry[] {
    return this.all<Row>("SELECT * FROM metrics ORDER BY at DESC LIMIT ?", limit).map(mapMetric);
  }

  // -------------------------------------------------------------------------
  // Facts, knowledge, skills

  addFact(fact: Fact): Fact {
    this.exec(
      "INSERT INTO facts (id, scope, workspace_id, text, source, confidence, privacy, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
      fact.id,
      fact.scope,
      fact.workspaceId ?? null,
      fact.text,
      fact.source,
      fact.confidence,
      fact.privacy,
      fact.createdAt,
      fact.expiresAt ?? null,
    );
    return fact;
  }

  listFacts(limit = 200): Fact[] {
    return this.all<Row>("SELECT * FROM facts ORDER BY created_at DESC LIMIT ?", limit).map(mapFact);
  }

  setFactPrivacy(id: string, privacy: Fact["privacy"]): void {
    this.exec("UPDATE facts SET privacy = ? WHERE id = ?", privacy, id);
  }

  deleteFact(id: string): boolean {
    const existing = this.one<{ id: string }>("SELECT id FROM facts WHERE id = ?", id);
    if (!existing) return false;
    this.exec("DELETE FROM facts WHERE id = ?", id);
    // Earlier versions put the words of the fact in the record of saving it.
    this.exec("UPDATE audit SET summary = 'Saved a fact' WHERE kind = 'memory.add' AND instr(data, ?) > 0", id);
    return true;
  }

  searchFacts(query: string, limit = 8): Fact[] {
    return rankFacts(this.listFacts(2000), query, limit);
  }

  addKnowledge(doc: KnowledgeDoc): KnowledgeDoc {
    this.exec(
      "INSERT INTO knowledge (id, title, body, source, created_at) VALUES (?, ?, ?, ?, ?)",
      doc.id,
      doc.title,
      doc.body,
      doc.source,
      doc.createdAt,
    );
    return doc;
  }

  listKnowledge(limit = 100): KnowledgeDoc[] {
    return this.all<Row>("SELECT * FROM knowledge ORDER BY created_at DESC LIMIT ?", limit).map(mapKnowledgeDoc);
  }

  deleteKnowledge(id: string): boolean {
    const existing = this.one<{ id: string }>("SELECT id FROM knowledge WHERE id = ?", id);
    if (!existing) return false;
    this.exec("DELETE FROM knowledge WHERE id = ?", id);
    return true;
  }

  addSkill(skill: SkillRecord): SkillRecord {
    this.exec(
      "INSERT INTO skills (id, name, description, body, origin, status, version, enabled, auto_load, applies_json, last_used_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
      skill.id,
      skill.name,
      skill.description,
      skill.body,
      skill.origin,
      skill.status,
      skill.version,
      skill.enabled === false ? 0 : 1,
      skill.autoLoad === false ? 0 : 1,
      skill.appliesTo ? JSON.stringify(skill.appliesTo) : null,
      skill.lastUsedAt ?? null,
      skill.createdAt,
    );
    return skill;
  }

  getSkill(id: string): SkillRecord | undefined {
    const row = this.one<Row>("SELECT * FROM skills WHERE id = ?", id);
    return row ? mapSkill(row) : undefined;
  }

  listSkills(): SkillRecord[] {
    return this.all<Row>("SELECT * FROM skills ORDER BY name ASC").map(mapSkill);
  }

  updateSkill(
    id: string,
    patch: Partial<Pick<SkillRecord, "status" | "body" | "description" | "version" | "lastUsedAt" | "enabled" | "autoLoad" | "appliesTo">>,
  ): SkillRecord | undefined {
    const current = this.getSkill(id);
    if (!current) return undefined;
    const next = { ...current, ...patch };
    this.exec(
      "UPDATE skills SET description = ?, body = ?, status = ?, version = ?, enabled = ?, auto_load = ?, applies_json = ?, last_used_at = ? WHERE id = ?",
      next.description,
      next.body,
      next.status,
      next.version,
      next.enabled === false ? 0 : 1,
      next.autoLoad === false ? 0 : 1,
      next.appliesTo ? JSON.stringify(next.appliesTo) : null,
      next.lastUsedAt ?? null,
      id,
    );
    return next;
  }

  // -------------------------------------------------------------------------
  // Durable runners (missions and loops)

  createRunner(runner: RunnerRecord): RunnerRecord {
    this.exec(
      `INSERT INTO runners (id, kind, title, objective, workspace_id, mode, access, route, skills_json, helper_id, status,
        max_turns, max_minutes, checkin_seconds, max_iterations, exit_condition, schedule_json, next_run_at, budget_tokens, budget_usd, turns, iterations,
        session_id, last_run_id, last_error, stop_reason, progress_json, created_at, updated_at, started_at, finished_at,
        next_checkin_at, last_checkin_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      runner.id,
      runner.kind,
      runner.title,
      runner.objective,
      runner.workspaceId,
      runner.mode,
      runner.access,
      runner.route,
      JSON.stringify(runner.skills),
      runner.helperId ?? null,
      runner.status,
      runner.maxTurns,
      runner.maxMinutes,
      runner.checkinSeconds,
      runner.maxIterations,
      runner.exitCondition ?? null,
      runner.schedule ? JSON.stringify(runner.schedule) : null,
      runner.nextRunAt ?? null,
      runner.budgetTokens ?? null,
      runner.budgetUsd ?? null,
      runner.turns,
      runner.iterations,
      runner.sessionId ?? null,
      runner.lastRunId ?? null,
      runner.lastError ?? null,
      runner.stopReason ?? null,
      JSON.stringify(runner.progress),
      runner.createdAt,
      runner.updatedAt,
      runner.startedAt ?? null,
      runner.finishedAt ?? null,
      runner.nextCheckinAt ?? null,
      runner.lastCheckinAt ?? null,
    );
    return runner;
  }

  getRunner(id: string): RunnerRecord | undefined {
    const row = this.one<Row>("SELECT * FROM runners WHERE id = ?", id);
    return row ? mapRunner(row) : undefined;
  }

  listRunners(limit = 100): RunnerRecord[] {
    return this.all<Row>("SELECT * FROM runners ORDER BY created_at DESC LIMIT ?", limit).map(mapRunner);
  }

  updateRunner(id: string, patch: Partial<RunnerRecord>): RunnerRecord | undefined {
    const current = this.getRunner(id);
    if (!current) return undefined;
    const next: RunnerRecord = { ...current, ...patch, updatedAt: nowUnix() };
    this.exec(
      `UPDATE runners SET title = ?, objective = ?, mode = ?, access = ?, route = ?, skills_json = ?, helper_id = ?, status = ?,
        max_turns = ?, max_minutes = ?, checkin_seconds = ?, max_iterations = ?, exit_condition = ?, schedule_json = ?, next_run_at = ?, budget_tokens = ?, budget_usd = ?,
        turns = ?, iterations = ?, session_id = ?, last_run_id = ?, last_error = ?, stop_reason = ?, progress_json = ?, updated_at = ?,
        started_at = ?, finished_at = ?, next_checkin_at = ?, last_checkin_at = ? WHERE id = ?`,
      next.title,
      next.objective,
      next.mode,
      next.access,
      next.route,
      JSON.stringify(next.skills),
      next.helperId ?? null,
      next.status,
      next.maxTurns,
      next.maxMinutes,
      next.checkinSeconds,
      next.maxIterations,
      next.exitCondition ?? null,
      next.schedule ? JSON.stringify(next.schedule) : null,
      next.nextRunAt ?? null,
      next.budgetTokens ?? null,
      next.budgetUsd ?? null,
      next.turns,
      next.iterations,
      next.sessionId ?? null,
      next.lastRunId ?? null,
      next.lastError ?? null,
      next.stopReason ?? null,
      JSON.stringify(next.progress),
      next.updatedAt,
      next.startedAt ?? null,
      next.finishedAt ?? null,
      next.nextCheckinAt ?? null,
      next.lastCheckinAt ?? null,
      id,
    );
    return next;
  }

  deleteRunner(id: string): boolean {
    const existing = this.getRunner(id);
    if (!existing) return false;
    this.exec("DELETE FROM runners WHERE id = ?", id);
    return true;
  }

  // -------------------------------------------------------------------------
  // Parallel helper lanes

  createLane(lane: LaneRecord): LaneRecord {
    this.exec(
      `INSERT INTO lanes (id, helper_id, helper_name, title, prompt, mode, workspace_id, status, output, changed_files_json,
        diff, skipped_json, worktree_path, changes_json, duration_ms, tokens, cost_usd, error, created_at, finished_at, merged_at, rejected_at, receipt)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      lane.id,
      lane.helperId,
      lane.helperName,
      lane.title,
      lane.prompt,
      lane.mode,
      lane.workspaceId,
      lane.status,
      lane.output,
      JSON.stringify(lane.changedFiles),
      lane.diff,
      JSON.stringify(lane.skipped),
      lane.worktreePath ?? null,
      lane.changes ? JSON.stringify(lane.changes) : null,
      lane.durationMs,
      lane.tokens ?? 0,
      lane.costUsd ?? 0,
      lane.error ?? null,
      lane.createdAt,
      lane.finishedAt ?? null,
      lane.mergedAt ?? null,
      lane.rejectedAt ?? null,
      lane.receipt ?? null,
    );
    return lane;
  }

  getLane(id: string): LaneRecord | undefined {
    const row = this.one<Row>("SELECT * FROM lanes WHERE id = ?", id);
    return row ? mapLane(row) : undefined;
  }

  listLanes(limit = 100): LaneRecord[] {
    return this.all<Row>("SELECT * FROM lanes ORDER BY created_at DESC, rowid DESC LIMIT ?", limit).map(mapLane);
  }

  updateLane(id: string, patch: Partial<LaneRecord>): LaneRecord | undefined {
    const current = this.getLane(id);
    if (!current) return undefined;
    const next: LaneRecord = { ...current, ...patch };
    this.exec(
      `UPDATE lanes SET status = ?, output = ?, changed_files_json = ?, diff = ?, skipped_json = ?, worktree_path = ?, changes_json = ?, duration_ms = ?, tokens = ?, cost_usd = ?, error = ?,
        finished_at = ?, merged_at = ?, rejected_at = ?, receipt = ? WHERE id = ?`,
      next.status,
      next.output,
      JSON.stringify(next.changedFiles),
      next.diff,
      JSON.stringify(next.skipped),
      next.worktreePath ?? null,
      next.changes ? JSON.stringify(next.changes) : null,
      next.durationMs,
      next.tokens ?? 0,
      next.costUsd ?? 0,
      next.error ?? null,
      next.finishedAt ?? null,
      next.mergedAt ?? null,
      next.rejectedAt ?? null,
      next.receipt ?? null,
      id,
    );
    return next;
  }

  // -------------------------------------------------------------------------
  // Wrapped apps: grants, receipts and handoffs

  addWrappedAppGrant(grant: WrappedAppGrant): WrappedAppGrant {
    this.exec(
      "INSERT INTO wrapped_app_grants (id, app_id, actions_json, created_at, expires_at, revoked_at) VALUES (?, ?, ?, ?, ?, ?)",
      grant.id,
      grant.appId,
      JSON.stringify(grant.actions),
      grant.createdAt,
      grant.expiresAt,
      grant.revokedAt ?? null,
    );
    return grant;
  }

  listWrappedAppGrants(appId?: string): WrappedAppGrant[] {
    const rows = appId
      ? this.all<Row>("SELECT * FROM wrapped_app_grants WHERE app_id = ? ORDER BY created_at DESC", appId)
      : this.all<Row>("SELECT * FROM wrapped_app_grants ORDER BY created_at DESC");
    return rows.map(mapWrappedAppGrant);
  }

  revokeWrappedAppGrant(id: string): WrappedAppGrant | undefined {
    this.exec("UPDATE wrapped_app_grants SET revoked_at = ? WHERE id = ?", nowUnix(), id);
    const row = this.one<Row>("SELECT * FROM wrapped_app_grants WHERE id = ?", id);
    return row ? mapWrappedAppGrant(row) : undefined;
  }

  addWrappedAppReceipt(receipt: WrappedAppReceipt): WrappedAppReceipt {
    this.exec(
      "INSERT INTO wrapped_app_receipts (id, app_id, action, at, summary, approved, result, canary) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
      receipt.id,
      receipt.appId,
      receipt.action,
      receipt.at,
      receipt.summary,
      receipt.approved ? 1 : 0,
      receipt.result,
      receipt.canary ? 1 : 0,
    );
    return receipt;
  }

  listWrappedAppReceipts(appId?: string, limit = 100): WrappedAppReceipt[] {
    const rows = appId
      ? this.all<Row>("SELECT * FROM wrapped_app_receipts WHERE app_id = ? ORDER BY at DESC LIMIT ?", appId, limit)
      : this.all<Row>("SELECT * FROM wrapped_app_receipts ORDER BY at DESC LIMIT ?", limit);
    return rows.map(mapWrappedAppReceipt);
  }

  createHandoff(handoff: HandoffRecord): HandoffRecord {
    this.exec(
      "INSERT INTO handoffs (id, app_id, kind, url, command, status, output, created_at, closed_at, note, cwd) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
      handoff.id,
      handoff.appId,
      handoff.kind,
      handoff.url ?? null,
      handoff.command ?? null,
      handoff.status,
      handoff.output,
      handoff.createdAt,
      handoff.closedAt ?? null,
      handoff.note,
      handoff.cwd ?? null,
    );
    return handoff;
  }

  getHandoff(id: string): HandoffRecord | undefined {
    const row = this.one<Row>("SELECT * FROM handoffs WHERE id = ?", id);
    return row ? mapHandoff(row) : undefined;
  }

  listHandoffs(limit = 50): HandoffRecord[] {
    return this.all<Row>("SELECT * FROM handoffs ORDER BY created_at DESC LIMIT ?", limit).map(mapHandoff);
  }

  updateHandoff(id: string, patch: Partial<HandoffRecord>): HandoffRecord | undefined {
    const current = this.getHandoff(id);
    if (!current) return undefined;
    const next = { ...current, ...patch };
    this.exec(
      "UPDATE handoffs SET status = ?, output = ?, closed_at = ? WHERE id = ?",
      next.status,
      next.output,
      next.closedAt ?? null,
      id,
    );
    return next;
  }

  // -------------------------------------------------------------------------
  // Jobs and outbox

  createJob(job: JobRecord): JobRecord {
    this.exec(
      "INSERT INTO jobs (id, title, prompt, workspace_id, schedule_json, access, route, mode, enabled, created_at, next_run_at, last_run_at, last_status, last_session_id, kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
      job.id,
      job.title,
      job.prompt,
      job.workspaceId ?? null,
      JSON.stringify(job.schedule),
      job.access,
      job.route,
      job.mode,
      job.enabled ? 1 : 0,
      job.createdAt,
      job.nextRunAt ?? null,
      job.lastRunAt ?? null,
      job.lastStatus ?? null,
      job.lastSessionId ?? null,
      job.kind ?? null,
    );
    return job;
  }

  getJob(id: string): JobRecord | undefined {
    const row = this.one<Row>("SELECT * FROM jobs WHERE id = ?", id);
    return row ? mapJob(row) : undefined;
  }

  listJobs(): JobRecord[] {
    return this.all<Row>("SELECT * FROM jobs ORDER BY created_at DESC").map(mapJob);
  }

  updateJob(id: string, patch: Partial<JobRecord> & { schedule?: JobSchedule }): JobRecord | undefined {
    const current = this.getJob(id);
    if (!current) return undefined;
    const next: JobRecord = { ...current, ...patch };
    this.exec(
      "UPDATE jobs SET title = ?, prompt = ?, workspace_id = ?, schedule_json = ?, access = ?, route = ?, mode = ?, enabled = ?, next_run_at = ?, last_run_at = ?, last_status = ?, last_session_id = ? WHERE id = ?",
      next.title,
      next.prompt,
      next.workspaceId ?? null,
      JSON.stringify(next.schedule),
      next.access,
      next.route,
      next.mode,
      next.enabled ? 1 : 0,
      next.nextRunAt ?? null,
      next.lastRunAt ?? null,
      next.lastStatus ?? null,
      next.lastSessionId ?? null,
      id,
    );
    return next;
  }

  deleteJob(id: string): boolean {
    const existing = this.getJob(id);
    if (!existing) return false;
    this.exec("DELETE FROM jobs WHERE id = ?", id);
    return true;
  }

  dueJobs(now: number): JobRecord[] {
    return this.all<Row>("SELECT * FROM jobs WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ?", now).map(mapJob);
  }

  createDraft(draft: OutboxDraft): OutboxDraft {
    this.exec(
      "INSERT INTO outbox (id, to_addr, subject, body, status, created_at, sent_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
      draft.id,
      draft.to,
      draft.subject,
      draft.body,
      draft.status,
      draft.createdAt,
      draft.sentAt ?? null,
    );
    return draft;
  }

  getDraft(id: string): OutboxDraft | undefined {
    const row = this.one<Row>("SELECT * FROM outbox WHERE id = ?", id);
    return row ? mapDraft(row) : undefined;
  }

  listDrafts(limit = 100): OutboxDraft[] {
    return this.all<Row>("SELECT * FROM outbox ORDER BY created_at DESC LIMIT ?", limit).map(mapDraft);
  }

  markDraftSent(id: string): OutboxDraft | undefined {
    this.exec("UPDATE outbox SET status = 'sent', sent_at = ? WHERE id = ?", nowUnix(), id);
    return this.getDraft(id);
  }

  deleteDraft(id: string): boolean {
    const existing = this.getDraft(id);
    if (!existing) return false;
    this.exec("DELETE FROM outbox WHERE id = ?", id);
    return true;
  }

  createQuestion(question: OwnerQuestion): OwnerQuestion {
    this.exec(
      "INSERT INTO questions (id, session_id, run_id, question, options_json, status, answer, created_at, answered_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
      question.id,
      question.sessionId,
      question.runId ?? null,
      question.question,
      question.options ? JSON.stringify(question.options) : null,
      question.status,
      question.answer ?? null,
      question.createdAt,
      question.answeredAt ?? null,
    );
    return question;
  }

  getQuestion(id: string): OwnerQuestion | undefined {
    const row = this.one<Row>("SELECT * FROM questions WHERE id = ?", id);
    return row ? mapQuestion(row) : undefined;
  }

  listQuestions(limit = 60): OwnerQuestion[] {
    return this.all<Row>("SELECT * FROM questions ORDER BY created_at DESC LIMIT ?", limit).map(mapQuestion);
  }

  answerQuestion(id: string, answer: string): OwnerQuestion | undefined {
    this.exec(
      "UPDATE questions SET status = 'answered', answer = ?, answered_at = ? WHERE id = ?",
      answer,
      nowUnix(),
      id,
    );
    return this.getQuestion(id);
  }

  cancelQuestion(id: string): OwnerQuestion | undefined {
    this.exec("UPDATE questions SET status = 'cancelled', answered_at = ? WHERE id = ?", nowUnix(), id);
    return this.getQuestion(id);
  }

  addBenchmark(report: BenchmarkReport): BenchmarkReport {
    this.exec(
      "INSERT INTO benchmarks (id, at, model, model_kind, report_json) VALUES (?, ?, ?, ?, ?)",
      report.id,
      report.at,
      report.model,
      report.modelKind,
      JSON.stringify(report),
    );
    return report;
  }

  listBenchmarks(limit = 30): BenchmarkReport[] {
    return this.all<Row>("SELECT * FROM benchmarks ORDER BY at DESC LIMIT ?", limit).map((row) => {
      const parsed = parseJson<Partial<BenchmarkReport>>(row.report_json, {});
      return {
        id: str(row.id),
        at: num(row.at),
        model: str(row.model),
        modelKind: str(row.model_kind),
        scenarios: Array.isArray(parsed.scenarios) ? parsed.scenarios : [],
        passed: num(parsed.passed),
        total: num(parsed.total),
        passRate: num(parsed.passRate),
        avgLatencyMs: num(parsed.avgLatencyMs),
        avgTtftMs: parsed.avgTtftMs === undefined ? undefined : num(parsed.avgTtftMs),
        toolPassRate: num(parsed.toolPassRate),
        tokensIn: num(parsed.tokensIn),
        tokensOut: num(parsed.tokensOut),
        costUsd: num(parsed.costUsd),
        analysis: optStr(parsed.analysis),
      };
    });
  }

  getMeta(key: string): string | undefined {
    const row = this.one<{ value: string }>("SELECT value FROM meta WHERE key = ?", key);
    return row?.value;
  }

  /** Measured load or tool-probe result for one installed model, keyed by Ollama digest. */
  getModelFit(digest: string): ModelFitRecord | undefined {
    const row = this.one<{ digest: string; fit: string; detail: string; at: number }>("SELECT digest, fit, detail, at FROM model_fit WHERE digest = ?", digest);
    return row ? { digest: row.digest, fit: row.fit as ModelFitRecord["fit"], detail: row.detail, at: row.at } : undefined;
  }

  setModelFit(record: ModelFitRecord): void {
    this.exec(
      "INSERT INTO model_fit (digest, fit, detail, at) VALUES (?, ?, ?, ?) ON CONFLICT(digest) DO UPDATE SET fit = excluded.fit, detail = excluded.detail, at = excluded.at",
      record.digest,
      record.fit,
      record.detail,
      record.at,
    );
  }

  /** Finished graded tasks. Keyed by digest, mode, task and run, so an interrupted job resumes where it stopped. */
  saveModelBench(record: ModelBenchRecord): void {
    this.exec(
      "INSERT INTO model_bench (digest, mode, task_id, run_index, model, category, passed, seconds, tokens_per_sec, detail, at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(digest, mode, task_id, run_index) DO UPDATE SET model = excluded.model, category = excluded.category, passed = excluded.passed, seconds = excluded.seconds, tokens_per_sec = excluded.tokens_per_sec, detail = excluded.detail, at = excluded.at, status = excluded.status",
      record.digest,
      record.mode,
      record.taskId,
      record.run,
      record.model,
      record.category,
      record.passed ? 1 : 0,
      record.seconds,
      record.tokensPerSec ?? null,
      record.detail,
      record.at,
      record.status === "error" ? "error" : "ok",
    );
  }

  /** Drops saved results for one digest and mode, so a fresh run is not resumed. */
  deleteModelBench(digest: string, mode: string): void {
    this.exec("DELETE FROM model_bench WHERE digest = ? AND mode = ?", digest, mode);
  }

  listModelBench(limit = 5000): ModelBenchRecord[] {
    return this.all<{ digest: string; mode: string; task_id: string; run_index: number; model: string; category: string; passed: number; seconds: number; tokens_per_sec: number | null; detail: string; at: number; status: string }>(
      "SELECT digest, mode, task_id, run_index, model, category, passed, seconds, tokens_per_sec, detail, at, status FROM model_bench ORDER BY at DESC LIMIT ?",
      limit,
    ).map((row) => ({
      digest: row.digest,
      mode: row.mode as ModelBenchRecord["mode"],
      taskId: row.task_id,
      run: row.run_index,
      model: row.model,
      category: row.category as ModelBenchRecord["category"],
      passed: row.passed === 1,
      seconds: row.seconds,
      tokensPerSec: row.tokens_per_sec ?? undefined,
      detail: row.detail,
      at: row.at,
      status: row.status === "error" ? "error" : "ok",
    }));
  }

  setMeta(key: string, value: string): void {
    this.exec(
      "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
      key,
      value,
    );
  }
}

// ---------------------------------------------------------------------------
// Row mappers (SQLite stores JSON text and 0/1 flags)

function num(value: unknown): number {
  return Number(value ?? 0);
}
function str(value: unknown): string {
  return String(value ?? "");
}
function optStr(value: unknown): string | undefined {
  return value === null || value === undefined ? undefined : String(value);
}
function parseJson<T>(value: unknown, fallback: T): T {
  try {
    return JSON.parse(String(value)) as T;
  } catch {
    return fallback;
  }
}

function mapWorkspace(row: Row): Workspace {
  return {
    id: str(row.id),
    name: str(row.name),
    path: str(row.path),
    isGit: Boolean(row.is_git),
    private: Boolean(row.private),
    createdAt: num(row.created_at),
  };
}
function mapSession(row: Row): SessionRecord {
  return {
    id: str(row.id),
    workspaceId: str(row.workspace_id),
    title: str(row.title),
    createdAt: num(row.created_at),
    updatedAt: num(row.updated_at),
    lastMessage: optStr(row.last_message),
  };
}
function mapEvent(row: Row): FaradayEvent {
  return {
    seq: num(row.seq),
    sessionId: str(row.session_id),
    runId: optStr(row.run_id),
    type: str(row.type) as FaradayEvent["type"],
    at: num(row.at),
    schemaVersion: 1,
    data: parseJson<Record<string, unknown>>(row.data, {}),
  };
}
function mapRun(row: Row): RunRecord {
  return {
    id: str(row.id),
    sessionId: str(row.session_id),
    workspaceId: str(row.workspace_id),
    status: str(row.status) as RunRecord["status"],
    mode: str(row.mode) as RunRecord["mode"],
    access: str(row.access) as RunRecord["access"],
    route: str(row.route) as RunRecord["route"],
    model: str(row.model),
    prompt: str(row.prompt),
    startedAt: num(row.started_at),
    finishedAt: row.finished_at === null ? undefined : num(row.finished_at),
    error: optStr(row.error),
  };
}
function mapArtifact(row: Row): Artifact {
  return {
    id: str(row.id),
    sessionId: str(row.session_id),
    runId: optStr(row.run_id),
    kind: str(row.kind) as Artifact["kind"],
    title: str(row.title),
    body: str(row.body),
    turn: row.turn === null ? undefined : num(row.turn),
    createdAt: num(row.created_at),
  };
}
function mapCheck(row: Row): CheckRecord {
  return {
    id: str(row.id),
    runId: str(row.run_id),
    sessionId: str(row.session_id),
    name: str(row.name),
    command: str(row.command),
    passed: Boolean(row.passed),
    output: str(row.output),
    durationMs: num(row.duration_ms),
    createdAt: num(row.created_at),
  };
}
function mapCheckpoint(row: Row): Checkpoint {
  return {
    id: str(row.id),
    runId: str(row.run_id),
    sessionId: str(row.session_id),
    workspaceId: str(row.workspace_id),
    path: str(row.path),
    existed: Boolean(row.existed),
    before: row.before === null ? null : str(row.before),
    after: row.after === null ? null : str(row.after),
    createdAt: num(row.created_at),
    revertedAt: row.reverted_at === null ? undefined : num(row.reverted_at),
  };
}
function mapApproval(row: Row): Approval {
  return {
    id: str(row.id),
    sessionId: optStr(row.session_id),
    runId: optStr(row.run_id),
    action: parseJson<Approval["action"]>(row.action_json, {
      kind: "config",
      tool: "unknown",
      summary: "Unknown action",
      preview: { kind: "none", body: "" },
      effects: {},
      dataClasses: [],
      reversible: false,
      risk: "high",
      ownerAct: false,
    }),
    status: str(row.status) as Approval["status"],
    decision: (optStr(row.decision) as Approval["decision"]) ?? undefined,
    createdAt: num(row.created_at),
    expiresAt: num(row.expires_at),
    decidedAt: row.decided_at === null ? undefined : num(row.decided_at),
  };
}
function mapGrant(row: Row): Grant {
  return {
    id: str(row.id),
    kind: str(row.kind) as Grant["kind"],
    tool: str(row.tool),
    scope: str(row.scope) as Grant["scope"],
    sessionId: optStr(row.session_id),
    workspaceId: optStr(row.workspace_id),
    createdAt: num(row.created_at),
    expiresAt: row.expires_at === null ? undefined : num(row.expires_at),
  };
}
function mapAudit(row: Row): AuditEntry {
  return {
    seq: num(row.seq),
    at: num(row.at),
    kind: str(row.kind),
    summary: str(row.summary),
    sessionId: optStr(row.session_id),
    runId: optStr(row.run_id),
    data: parseJson<Record<string, unknown>>(row.data, {}),
  };
}
function mapFact(row: Row): Fact {
  return {
    id: str(row.id),
    scope: str(row.scope) as Fact["scope"],
    workspaceId: optStr(row.workspace_id),
    text: str(row.text),
    source: str(row.source),
    confidence: num(row.confidence),
    privacy: str(row.privacy) as Fact["privacy"],
    createdAt: num(row.created_at),
    expiresAt: row.expires_at === null ? undefined : num(row.expires_at),
  };
}
function mapKnowledgeDoc(row: Row): KnowledgeDoc {
  return {
    id: str(row.id),
    title: str(row.title),
    body: str(row.body),
    source: str(row.source),
    createdAt: num(row.created_at),
  };
}
function mapSkill(row: Row): SkillRecord {
  return {
    id: str(row.id),
    name: str(row.name),
    description: str(row.description),
    body: str(row.body),
    origin: str(row.origin) as SkillRecord["origin"],
    status: str(row.status) as SkillRecord["status"],
    version: num(row.version),
    enabled: row.enabled === undefined || row.enabled === null ? true : Boolean(row.enabled),
    autoLoad: row.auto_load === undefined || row.auto_load === null ? true : Boolean(row.auto_load),
    appliesTo: row.applies_json ? parseJson<SkillRecord["appliesTo"]>(row.applies_json, undefined) : undefined,
    lastUsedAt: row.last_used_at === null ? undefined : num(row.last_used_at),
    createdAt: num(row.created_at),
  };
}
function mapRunner(row: Row): RunnerRecord {
  return {
    id: str(row.id),
    kind: str(row.kind) as RunnerRecord["kind"],
    title: str(row.title),
    objective: str(row.objective),
    workspaceId: str(row.workspace_id),
    mode: str(row.mode) as RunnerRecord["mode"],
    access: str(row.access) as RunnerRecord["access"],
    route: str(row.route) as RunnerRecord["route"],
    skills: parseJson<string[]>(row.skills_json, []),
    helperId: optStr(row.helper_id),
    status: str(row.status) as RunnerRecord["status"],
    maxTurns: num(row.max_turns),
    maxMinutes: num(row.max_minutes),
    checkinSeconds: num(row.checkin_seconds),
    maxIterations: num(row.max_iterations),
    exitCondition: optStr(row.exit_condition),
    schedule: row.schedule_json ? parseJson<JobSchedule>(row.schedule_json, undefined as never) : undefined,
    nextRunAt: row.next_run_at === null || row.next_run_at === undefined ? undefined : num(row.next_run_at),
    budgetTokens: row.budget_tokens === null ? undefined : num(row.budget_tokens),
    budgetUsd: row.budget_usd === null ? undefined : num(row.budget_usd),
    turns: num(row.turns),
    iterations: num(row.iterations),
    sessionId: optStr(row.session_id),
    lastRunId: optStr(row.last_run_id),
    lastError: optStr(row.last_error),
    stopReason: optStr(row.stop_reason),
    progress: parseJson<string[]>(row.progress_json, []),
    createdAt: num(row.created_at),
    updatedAt: num(row.updated_at),
    startedAt: row.started_at === null ? undefined : num(row.started_at),
    finishedAt: row.finished_at === null ? undefined : num(row.finished_at),
    nextCheckinAt: row.next_checkin_at === null ? undefined : num(row.next_checkin_at),
    lastCheckinAt: row.last_checkin_at === null ? undefined : num(row.last_checkin_at),
  };
}
function mapLane(row: Row): LaneRecord {
  return {
    id: str(row.id),
    helperId: str(row.helper_id),
    helperName: str(row.helper_name),
    title: str(row.title),
    prompt: str(row.prompt),
    mode: str(row.mode) as LaneRecord["mode"],
    workspaceId: str(row.workspace_id),
    status: str(row.status) as LaneRecord["status"],
    output: str(row.output),
    changedFiles: parseJson<string[]>(row.changed_files_json, []),
    diff: str(row.diff),
    skipped: parseJson<string[]>(row.skipped_json, []),
    worktreePath: optStr(row.worktree_path),
    changes: row.changes_json ? parseJson<LaneRecord["changes"]>(row.changes_json, []) : undefined,
    durationMs: num(row.duration_ms),
    tokens: row.tokens === undefined ? 0 : num(row.tokens),
    costUsd: row.cost_usd === undefined ? 0 : Number(row.cost_usd ?? 0),
    error: optStr(row.error),
    createdAt: num(row.created_at),
    finishedAt: row.finished_at === null ? undefined : num(row.finished_at),
    mergedAt: row.merged_at === null ? undefined : num(row.merged_at),
    rejectedAt: row.rejected_at === null ? undefined : num(row.rejected_at),
    receipt: optStr(row.receipt),
  };
}
function mapWrappedAppGrant(row: Row): WrappedAppGrant {
  return {
    id: str(row.id),
    appId: str(row.app_id),
    actions: parseJson<string[]>(row.actions_json, []),
    createdAt: num(row.created_at),
    expiresAt: num(row.expires_at),
    revokedAt: row.revoked_at === null ? undefined : num(row.revoked_at),
  };
}
function mapWrappedAppReceipt(row: Row): WrappedAppReceipt {
  return {
    id: str(row.id),
    appId: str(row.app_id),
    action: str(row.action),
    at: num(row.at),
    summary: str(row.summary),
    approved: Boolean(row.approved),
    result: str(row.result),
    canary: Boolean(row.canary),
  };
}
function mapHandoff(row: Row): HandoffRecord {
  return {
    id: str(row.id),
    appId: str(row.app_id),
    kind: str(row.kind) as HandoffRecord["kind"],
    url: optStr(row.url),
    command: optStr(row.command),
    status: str(row.status) as HandoffRecord["status"],
    output: str(row.output),
    createdAt: num(row.created_at),
    closedAt: row.closed_at === null ? undefined : num(row.closed_at),
    note: str(row.note),
    cwd: optStr(row.cwd),
  };
}
function mapJob(row: Row): JobRecord {
  return {
    id: str(row.id),
    ...(row.kind === "reminder" ? { kind: "reminder" as const } : {}),
    title: str(row.title),
    prompt: str(row.prompt),
    workspaceId: optStr(row.workspace_id),
    schedule: parseJson<JobSchedule>(row.schedule_json, { kind: "hourly" }),
    access: str(row.access) as JobRecord["access"],
    route: str(row.route) as JobRecord["route"],
    mode: str(row.mode) as JobRecord["mode"],
    enabled: Boolean(row.enabled),
    createdAt: num(row.created_at),
    nextRunAt: row.next_run_at === null ? undefined : num(row.next_run_at),
    lastRunAt: row.last_run_at === null ? undefined : num(row.last_run_at),
    lastStatus: optStr(row.last_status),
    lastSessionId: optStr(row.last_session_id),
  };
}
function mapDraft(row: Row): OutboxDraft {
  return {
    id: str(row.id),
    to: str(row.to_addr),
    subject: str(row.subject),
    body: str(row.body),
    status: str(row.status) as OutboxDraft["status"],
    createdAt: num(row.created_at),
    sentAt: row.sent_at === null ? undefined : num(row.sent_at),
  };
}
function mapQuestion(row: Row): OwnerQuestion {
  return {
    id: str(row.id),
    sessionId: str(row.session_id),
    runId: optStr(row.run_id),
    question: str(row.question),
    options: row.options_json === null ? undefined : parseJson<string[]>(row.options_json, []),
    status: str(row.status) as OwnerQuestion["status"],
    answer: optStr(row.answer),
    createdAt: num(row.created_at),
    answeredAt: row.answered_at === null ? undefined : num(row.answered_at),
  };
}
function mapMetric(row: Row): MetricEntry {
  return {
    id: str(row.id),
    at: num(row.at),
    kind: str(row.kind) as MetricEntry["kind"],
    name: str(row.name),
    tokensIn: num(row.tokens_in),
    tokensOut: num(row.tokens_out),
    costUsd: num(row.cost_usd),
    durationMs: num(row.duration_ms),
    meta: parseJson<Record<string, unknown>>(row.meta_json, {}),
  };
}

export type { ConnectorRecord, DeviceRecord, PackRecord, Passport };

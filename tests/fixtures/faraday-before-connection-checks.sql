-- A database written by the store before connection_checks existed.
BEGIN TRANSACTION;
CREATE TABLE approvals (
        id TEXT PRIMARY KEY, session_id TEXT, run_id TEXT, action_json TEXT NOT NULL, status TEXT NOT NULL,
        decision TEXT, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, decided_at INTEGER
      );
CREATE TABLE artifacts (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, run_id TEXT, kind TEXT NOT NULL, title TEXT NOT NULL,
        body TEXT NOT NULL, turn INTEGER, created_at INTEGER NOT NULL
      );
CREATE TABLE audit (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, kind TEXT NOT NULL, summary TEXT NOT NULL,
        session_id TEXT, run_id TEXT, data TEXT NOT NULL
      );
CREATE TABLE benchmarks (
        id TEXT PRIMARY KEY, at INTEGER NOT NULL, model TEXT NOT NULL, model_kind TEXT NOT NULL, report_json TEXT NOT NULL
      );
CREATE TABLE checkpoints (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL, session_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
        path TEXT NOT NULL, existed INTEGER NOT NULL, before TEXT, after TEXT, created_at INTEGER NOT NULL, reverted_at INTEGER
      );
CREATE TABLE checks (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL, session_id TEXT NOT NULL, name TEXT NOT NULL, command TEXT NOT NULL,
        passed INTEGER NOT NULL, output TEXT NOT NULL, duration_ms INTEGER NOT NULL, created_at INTEGER NOT NULL
      );
CREATE TABLE events (
        session_id TEXT NOT NULL, seq INTEGER NOT NULL, run_id TEXT, type TEXT NOT NULL,
        at INTEGER NOT NULL, schema_version INTEGER NOT NULL DEFAULT 1, data TEXT NOT NULL,
        PRIMARY KEY (session_id, seq)
      );
INSERT INTO "events" VALUES('ses_fixture',1,NULL,'note',1797567510,1,'{"text":"written by the unmodified store"}');
CREATE TABLE facts (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, workspace_id TEXT, text TEXT NOT NULL, source TEXT NOT NULL,
        confidence REAL NOT NULL, privacy TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER
      );
CREATE TABLE fence_receipts (
        id TEXT PRIMARY KEY, at INTEGER NOT NULL, target TEXT NOT NULL, summary TEXT NOT NULL,
        findings_json TEXT NOT NULL, reason TEXT NOT NULL
      );
CREATE TABLE grants (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, tool TEXT NOT NULL, scope TEXT NOT NULL, session_id TEXT,
        workspace_id TEXT, created_at INTEGER NOT NULL, expires_at INTEGER
      );
CREATE TABLE handoffs (
        id TEXT PRIMARY KEY, app_id TEXT NOT NULL, kind TEXT NOT NULL, url TEXT, command TEXT,
        status TEXT NOT NULL, output TEXT NOT NULL, created_at INTEGER NOT NULL, closed_at INTEGER, note TEXT NOT NULL
      );
CREATE TABLE jobs (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, prompt TEXT NOT NULL, workspace_id TEXT, schedule_json TEXT NOT NULL,
        access TEXT NOT NULL, route TEXT NOT NULL, mode TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
        created_at INTEGER NOT NULL, next_run_at INTEGER, last_run_at INTEGER, last_status TEXT, last_session_id TEXT
      );
CREATE TABLE knowledge (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, source TEXT NOT NULL, created_at INTEGER NOT NULL
      );
CREATE TABLE lanes (
        id TEXT PRIMARY KEY, helper_id TEXT NOT NULL, helper_name TEXT NOT NULL, title TEXT NOT NULL,
        prompt TEXT NOT NULL, mode TEXT NOT NULL, workspace_id TEXT NOT NULL, status TEXT NOT NULL,
        output TEXT NOT NULL, changed_files_json TEXT NOT NULL, diff TEXT NOT NULL, skipped_json TEXT NOT NULL,
        worktree_path TEXT, changes_json TEXT, duration_ms INTEGER NOT NULL DEFAULT 0, tokens INTEGER NOT NULL DEFAULT 0,
        cost_usd REAL NOT NULL DEFAULT 0, error TEXT, created_at INTEGER NOT NULL, finished_at INTEGER,
        merged_at INTEGER, rejected_at INTEGER, receipt TEXT
      );
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE metrics (
        id TEXT PRIMARY KEY, at INTEGER NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
        tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
        cost_usd REAL NOT NULL DEFAULT 0, duration_ms INTEGER NOT NULL DEFAULT 0, meta_json TEXT
      );
CREATE TABLE model_bench (
        digest TEXT NOT NULL, mode TEXT NOT NULL, task_id TEXT NOT NULL, run_index INTEGER NOT NULL,
        model TEXT NOT NULL, category TEXT NOT NULL, passed INTEGER NOT NULL, seconds REAL NOT NULL,
        tokens_per_sec REAL, detail TEXT NOT NULL, at INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'ok',
        PRIMARY KEY (digest, mode, task_id, run_index)
      );
CREATE TABLE model_fit (
        digest TEXT PRIMARY KEY, fit TEXT NOT NULL, detail TEXT NOT NULL, at INTEGER NOT NULL
      );
CREATE TABLE outbox (
        id TEXT PRIMARY KEY, to_addr TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
        status TEXT NOT NULL, created_at INTEGER NOT NULL, sent_at INTEGER
      );
CREATE TABLE questions (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, run_id TEXT, question TEXT NOT NULL,
        options_json TEXT, status TEXT NOT NULL, answer TEXT, created_at INTEGER NOT NULL, answered_at INTEGER
      );
CREATE TABLE runners (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, objective TEXT NOT NULL,
        workspace_id TEXT NOT NULL, mode TEXT NOT NULL, access TEXT NOT NULL, route TEXT NOT NULL,
        skills_json TEXT NOT NULL, helper_id TEXT, status TEXT NOT NULL, max_turns INTEGER NOT NULL,
        max_minutes INTEGER NOT NULL, checkin_seconds INTEGER NOT NULL, max_iterations INTEGER NOT NULL,
        exit_condition TEXT, schedule_json TEXT, next_run_at INTEGER, budget_tokens INTEGER, budget_usd REAL, turns INTEGER NOT NULL DEFAULT 0,
        iterations INTEGER NOT NULL DEFAULT 0, session_id TEXT, last_run_id TEXT, last_error TEXT,
        stop_reason TEXT, progress_json TEXT NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
        started_at INTEGER, finished_at INTEGER, next_checkin_at INTEGER, last_checkin_at INTEGER
      );
CREATE TABLE runs (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, workspace_id TEXT NOT NULL, status TEXT NOT NULL,
        mode TEXT NOT NULL, access TEXT NOT NULL, route TEXT NOT NULL, model TEXT NOT NULL, prompt TEXT NOT NULL,
        started_at INTEGER NOT NULL, finished_at INTEGER, error TEXT
      );
CREATE TABLE sessions (
        id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, title TEXT NOT NULL,
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, last_message TEXT, turn_count INTEGER NOT NULL DEFAULT 0
      );
INSERT INTO "sessions" VALUES('ses_fixture','ws_fixture','before',1,1797567510,NULL,0);
CREATE TABLE skills (
        id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, description TEXT NOT NULL, body TEXT NOT NULL,
        origin TEXT NOT NULL, status TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
        enabled INTEGER NOT NULL DEFAULT 1, auto_load INTEGER NOT NULL DEFAULT 1, applies_json TEXT,
        last_used_at INTEGER, created_at INTEGER NOT NULL
      );
CREATE TABLE workspaces (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
        is_git INTEGER NOT NULL DEFAULT 0, private INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL
      );
INSERT INTO "workspaces" VALUES('ws_fixture','fixture','/tmp/fixture/ws',0,0,1);
CREATE TABLE wrapped_app_grants (
        id TEXT PRIMARY KEY, app_id TEXT NOT NULL, actions_json TEXT NOT NULL, created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL, revoked_at INTEGER
      );
CREATE TABLE wrapped_app_receipts (
        id TEXT PRIMARY KEY, app_id TEXT NOT NULL, action TEXT NOT NULL, at INTEGER NOT NULL,
        summary TEXT NOT NULL, approved INTEGER NOT NULL, result TEXT NOT NULL, canary INTEGER NOT NULL DEFAULT 0
      );
COMMIT;

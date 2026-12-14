"""SQLite storage for the workbench, separate from canonical session JSON."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import paths
from ..persona_names import canonical_persona

SCHEMA_VERSION = 2
CHATS_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS chats (id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', "
    "project TEXT NOT NULL DEFAULT '', session_id TEXT NOT NULL DEFAULT '', "
    "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
)
PROJECTS_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS projects (path TEXT PRIMARY KEY, name TEXT NOT NULL, "
    "pinned INTEGER NOT NULL DEFAULT 0, added_at TEXT NOT NULL, last_opened_at TEXT)"
)
PREFERENCE_SECTIONS = (
    "home",
    "website",
    "network",
    "daemons",
    "automations",
    "agents",
    "providers",
    "logs",
    "settings",
)
PREFERENCE_WIDGETS = ("control", "runs", "conversations", "quick_actions")
PREFERENCE_WALLPAPERS = ("off", "nebula", "sparky", "vesper", "bare")
EXPERIENCE_LEVELS = ("never_coded", "know_a_little", "developer")
LEGACY_SECTION_MAP = {
    "overview": "home",
    "sites": "website",
    "store": "website",
    "knowledge": "website",
    "operations": "daemons",
    "integrations": "agents",
    "mcp": "agents",
    "plugins": "agents",
    "rewards": "home",
}
PREFERENCE_DEFAULTS: dict[str, Any] = {
    "sidebar": list(PREFERENCE_SECTIONS),
    "collapsed": [],
    "home_widgets": list(PREFERENCE_WIDGETS),
    "wallpaper": "off",
    "reduced_motion": False,
    "experience_level": "know_a_little",
}
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, session_id TEXT NOT NULL DEFAULT '', workspace TEXT NOT NULL DEFAULT '', agent TEXT NOT NULL DEFAULT 'builder', mode TEXT NOT NULL DEFAULT 'build', perms TEXT NOT NULL DEFAULT 'smart', status TEXT NOT NULL DEFAULT 'queued', prompt TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, owner_pid INTEGER, heartbeat_at TEXT, reason TEXT NOT NULL DEFAULT '', budget TEXT NOT NULL DEFAULT '{}', worktree TEXT NOT NULL DEFAULT '')",
    "CREATE TABLE IF NOT EXISTS run_events (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE, seq INTEGER NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(run_id, seq))",
    "CREATE TABLE IF NOT EXISTS approvals (id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE, kind TEXT NOT NULL, target TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL, expires_at TEXT)",
    "CREATE TABLE IF NOT EXISTS conversation_index (session_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '[]', turns INTEGER NOT NULL DEFAULT 0, cwd TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL, search_text TEXT NOT NULL DEFAULT '', available INTEGER NOT NULL DEFAULT 1, detail TEXT NOT NULL DEFAULT '')",
    "CREATE TABLE IF NOT EXISTS settings_revisions (id TEXT PRIMARY KEY, section TEXT NOT NULL, path TEXT NOT NULL, diff TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, applied INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS plugin_registry (id TEXT PRIMARY KEY, path TEXT NOT NULL, manifest TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'installed', updated_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS mcp_registry (id TEXT PRIMARY KEY, config TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'stopped', updated_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS workspaces (id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, label TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, last_opened TEXT)",
    PROJECTS_SCHEMA,
    "CREATE TABLE IF NOT EXISTS preferences (id TEXT PRIMARY KEY CHECK (id = 'owner'), data TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS runs_workspace_created ON runs(workspace, created_at)",
    "CREATE INDEX IF NOT EXISTS run_events_run_seq ON run_events(run_id, seq)",
    "CREATE INDEX IF NOT EXISTS approvals_run_status ON approvals(run_id, status)",
)


class StoreError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _copy_defaults() -> dict[str, Any]:
    return {
        key: list(value) if isinstance(value, list) else value
        for key, value in PREFERENCE_DEFAULTS.items()
    }


def _check_names(value: Any, allowed: tuple[str, ...], key: str) -> None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise StoreError(f"{key} must be a list of section names")
    if len(set(value)) != len(value):
        raise StoreError(f"{key} contains duplicates")
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise StoreError(f"{key} contains unknown entries: {', '.join(unknown)}")


def _upgrade_sections(value: Any) -> Any:
    """Map the pre-2026-11-25 Freebuff-style section names once, in order."""
    if not isinstance(value, list):
        return value
    upgraded: list[str] = []
    for item in value:
        mapped = LEGACY_SECTION_MAP.get(item, item) if isinstance(item, str) else item
        if mapped not in upgraded:
            upgraded.append(mapped)
    return upgraded


def _upgrade_preferences(stored: dict[str, Any]) -> dict[str, Any]:
    upgraded = dict(stored)
    for key in ("sidebar", "collapsed"):
        if key in upgraded:
            upgraded[key] = _upgrade_sections(upgraded[key])
    return upgraded


def validate_preferences(value: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise StoreError("preferences must be an object")
    unknown = sorted(set(value) - set(PREFERENCE_DEFAULTS))
    if unknown:
        raise StoreError(f"unknown preference key(s): {', '.join(unknown)}")
    merged = {**_copy_defaults(), **value}
    merged["wallpaper"] = canonical_persona(merged["wallpaper"])
    _check_names(merged["sidebar"], PREFERENCE_SECTIONS, "sidebar")
    _check_names(merged["collapsed"], PREFERENCE_SECTIONS, "collapsed")
    _check_names(merged["home_widgets"], PREFERENCE_WIDGETS, "home_widgets")
    if merged["wallpaper"] not in PREFERENCE_WALLPAPERS:
        raise StoreError("wallpaper must be off, nebula, sparky, vesper or bare")
    if not isinstance(merged["reduced_motion"], bool):
        raise StoreError("reduced_motion must be a boolean")
    if merged["experience_level"] not in EXPERIENCE_LEVELS:
        raise StoreError(
            f"experience_level must be one of {', '.join(EXPERIENCE_LEVELS)}"
        )
    return merged


def _pid_alive(pid: int | None) -> bool:
    """True when `pid` names a running process (a missing pid is not alive)."""
    if not pid or pid < 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists; it is just not ours to signal
    return True


class WorkbenchStore:
    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = Path(path).expanduser() if path else paths.workbench_db()
        self._local = threading.local()

    def _connect(self) -> sqlite3.Connection:
        if not self.path.parent.is_dir():
            raise StoreError(f"parent directory does not exist: {self.path.parent}")
        try:
            connection = sqlite3.connect(
                self.path, timeout=10, isolation_level=None, check_same_thread=False
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=5000")
        except sqlite3.Error as exc:
            raise StoreError(f"cannot open {self.path}: {exc}") from exc
        with contextlib.suppress(OSError):
            os.chmod(self.path, 0o600)
        return connection

    def connection(self) -> sqlite3.Connection:
        connection = getattr(self._local, "connection", None)
        if connection is None:
            connection = self._local.connection = self._connect()
        return connection

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connection()
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield connection
        except BaseException:
            connection.rollback()
            raise
        else:
            connection.commit()

    @property
    def schema_version(self) -> int:
        return int(self.connection().execute("PRAGMA user_version").fetchone()[0])

    def migrate(self) -> int:
        current = self.schema_version
        if current > SCHEMA_VERSION:
            raise StoreError(
                f"unknown workbench schema version {current}; this code supports {SCHEMA_VERSION}"
            )
        if current == 0:
            with self.transaction() as connection:
                for statement in SCHEMA:
                    connection.execute(statement)
                connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        elif current == 1:
            with self.transaction() as connection:
                connection.execute(
                    "ALTER TABLE runs ADD COLUMN reason TEXT NOT NULL DEFAULT ''"
                )
                connection.execute(
                    "ALTER TABLE runs ADD COLUMN budget TEXT NOT NULL DEFAULT '{}'"
                )
                connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        with self.transaction() as connection:
            connection.execute(PROJECTS_SCHEMA)
            # Added without a new version, so a database this code opened still opens in the code before it.
            if not any(row[1] == "worktree" for row in connection.execute("PRAGMA table_info(runs)")):
                connection.execute("ALTER TABLE runs ADD COLUMN worktree TEXT NOT NULL DEFAULT ''")
        with self.transaction() as connection:
            connection.execute(CHATS_SCHEMA)
        return self.schema_version

    def _project(self, path: str) -> dict[str, Any] | None:
        row = (
            self.connection()
            .execute(
                "SELECT path, name, pinned, added_at, last_opened_at FROM projects WHERE path = ?",
                (path,),
            )
            .fetchone()
        )
        return dict(row) if row is not None else None

    def list_projects(self) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self.connection()
            .execute(
                "SELECT path, name, pinned, added_at, last_opened_at FROM projects "
                "ORDER BY pinned DESC, "
                "CASE WHEN last_opened_at IS NULL THEN 1 ELSE 0 END, "
                "last_opened_at DESC, name, path"
            )
            .fetchall()
        ]

    def add_project(self, path: str, name: str | None = None) -> dict[str, Any]:
        resolved = str(path)
        label = str(name) if name else (Path(resolved).name or resolved)
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO projects (path, name, added_at) VALUES (?, ?, ?) "
                "ON CONFLICT(path) DO NOTHING",
                (resolved, label, _now()),
            )
        return self._project(resolved) or {}

    def remove_project(self, path: str) -> bool:
        with self.transaction() as connection:
            changed = connection.execute(
                "DELETE FROM projects WHERE path = ?", (str(path),)
            ).rowcount
        return bool(changed)

    def touch_project(self, path: str) -> dict[str, Any] | None:
        resolved = str(path)
        with self.transaction() as connection:
            changed = connection.execute(
                "UPDATE projects SET last_opened_at = ? WHERE path = ?",
                (_now(), resolved),
            ).rowcount
        return self._project(resolved) if changed else None

    def pin_project(self, path: str, pinned: bool) -> dict[str, Any] | None:
        resolved = str(path)
        with self.transaction() as connection:
            changed = connection.execute(
                "UPDATE projects SET pinned = ? WHERE path = ?",
                (1 if pinned else 0, resolved),
            ).rowcount
        return self._project(resolved) if changed else None

    def _chat_row(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "id": row["id"],
            "title": row["title"],
            "project": row["project"],
            "session_id": row["session_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def add_chat(self, id: str, title: str = "", session_id: str = "", project: str = "") -> dict[str, Any]:
        now = _now()
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO chats (id, title, project, session_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (id, title, project, session_id, now, now),
            )
        return self.get_chat(id)

    def list_chats(self) -> list[dict[str, Any]]:
        rows = (
            self.connection()
            .execute(
                "SELECT id, title, project, session_id, created_at, updated_at FROM chats "
                "ORDER BY created_at DESC"
            )
            .fetchall()
        )
        return [self._chat_row(row) for row in rows]

    def get_chat(self, id: str) -> dict[str, Any] | None:
        row = (
            self.connection()
            .execute("SELECT * FROM chats WHERE id = ?", (id,))
            .fetchone()
        )
        return self._chat_row(row)

    def update_chat(self, id: str, title: str | None = None, session_id: str | None = None, project: str | None = None) -> dict[str, Any] | None:
        now = _now()
        parts: list[str] = []
        params: list[Any] = []
        if title is not None:
            parts.append("title = ?")
            params.append(title)
        if session_id is not None:
            parts.append("session_id = ?")
            params.append(session_id)
        if project is not None:
            parts.append("project = ?")
            params.append(project)
        if not parts:
            return self.get_chat(id)
        parts.append("updated_at = ?")
        params.append(now)
        params.append(id)
        with self.transaction() as connection:
            changed = connection.execute(
                f"UPDATE chats SET {', '.join(parts)} WHERE id = ?",
                params,
            ).rowcount
        return self.get_chat(id) if changed else None

    def remove_chat(self, id: str) -> bool:
        with self.transaction() as connection:
            changed = connection.execute(
                "DELETE FROM chats WHERE id = ?", (id,)
            ).rowcount
        return bool(changed)

    def list_runs(self, *, workspace: str = "", limit: int = 10) -> list[dict[str, Any]]:
        """Newest runs first, for one workspace or across all (indexed on workspace and time)."""
        limit = max(1, min(50, int(limit)))
        columns = "id, session_id, workspace, agent, mode, perms, status, reason, prompt, created_at, updated_at, worktree"
        with self.transaction() as connection:
            if workspace:
                cursor = connection.execute(
                    f"SELECT {columns} FROM runs WHERE workspace = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (workspace, limit),
                )
            else:
                cursor = connection.execute(
                    f"SELECT {columns} FROM runs ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
                )
            return [dict(row) for row in cursor.fetchall()]

    def create_run(
        self,
        run_id: str,
        *,
        session_id: str = "",
        workspace: str = "",
        agent: str = "builder",
        mode: str = "build",
        perms: str = "smart",
        prompt: str = "",
        status: str = "queued",
        owner_pid: int | None = None,
        heartbeat_at: str | None = None,
        reason: str = "",
        budget: dict[str, Any] | None = None,
        worktree: str = "",
    ) -> dict[str, Any]:
        now = _now()
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO runs (id, session_id, workspace, agent, mode, perms, status, prompt, "
                "created_at, updated_at, owner_pid, heartbeat_at, reason, budget, worktree) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    session_id,
                    workspace,
                    agent,
                    mode,
                    perms,
                    status,
                    prompt,
                    now,
                    now,
                    owner_pid,
                    heartbeat_at or now,
                    reason,
                    json.dumps(budget or {}, sort_keys=True, default=str),
                    worktree,
                ),
            )
        return self.run(run_id) or {}

    def runs_for_session(self, session_id: str) -> list[dict[str, Any]]:
        """Earlier runs in one session, oldest first, with their free-form budget data."""
        if not session_id:
            return []
        rows = (
            self.connection()
            .execute(
                "SELECT id, session_id, prompt, budget, workspace, worktree FROM runs WHERE session_id = ? "
                "ORDER BY created_at, rowid",
                (session_id,),
            )
            .fetchall()
        )
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                budget = json.loads(item.get("budget") or "{}")
            except (TypeError, ValueError):
                budget = {}
            item["budget"] = budget if isinstance(budget, dict) else {}
            out.append(item)
        return out

    def run(self, run_id: str) -> dict[str, Any] | None:
        row = (
            self.connection()
            .execute("SELECT * FROM runs WHERE id = ?", (run_id,))
            .fetchone()
        )
        if row is None:
            return None
        parsed = dict(row)
        try:
            budget = json.loads(parsed.get("budget") or "{}")
        except (TypeError, ValueError):
            budget = {}
        parsed["budget"] = budget if isinstance(budget, dict) else {}
        return parsed

    def set_outcome(
        self,
        run_id: str,
        status: str,
        *,
        reason: str = "",
        budget: dict[str, Any] | None = None,
    ) -> None:
        now = _now()
        with self.transaction() as connection:
            connection.execute(
                "UPDATE runs SET status = ?, reason = ?, budget = ?, updated_at = ?, heartbeat_at = ? WHERE id = ?",
                (
                    status,
                    reason,
                    json.dumps(budget or {}, sort_keys=True, default=str),
                    now,
                    now,
                    run_id,
                ),
            )

    def preferences(self) -> dict[str, Any]:
        row = (
            self.connection()
            .execute("SELECT data FROM preferences WHERE id = 'owner'")
            .fetchone()
        )
        if row is None:
            return _copy_defaults()
        try:
            stored = json.loads(row["data"])
            if not isinstance(stored, dict):
                raise TypeError("not an object")
            return validate_preferences(_upgrade_preferences(stored))
        except (ValueError, TypeError, StoreError) as exc:
            raise StoreError(f"stored preferences are invalid: {exc}") from exc

    def save_preferences(self, patch: dict[str, Any]) -> dict[str, Any]:
        merged = validate_preferences({**self.preferences(), **patch})
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO preferences (id, data, updated_at) VALUES ('owner', ?, ?) ON CONFLICT(id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at",
                (json.dumps(merged, sort_keys=True), _now()),
            )
        return merged

    def reset_preferences(self) -> dict[str, Any]:
        """Replace the owner document without trusting whatever was stored."""
        defaults = _copy_defaults()
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO preferences (id, data, updated_at) VALUES ('owner', ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at",
                (json.dumps(defaults, sort_keys=True), _now()),
            )
        return defaults

    def reconcile_orphans(self, owner_pid: int) -> int:
        """Fail runs that no live process owns and expire their approvals.

        "Owns" means the recorded `owner_pid` is a process that still exists. Another live
        process (a second `faraday run`, the console, the dashboard) shares this database
        and its runs are left alone; failing them on every start-up killed concurrent runs.
        """
        live = ("queued", "running", "awaiting_approval")
        with self.transaction() as connection:
            rows = connection.execute(
                "SELECT id, owner_pid FROM runs WHERE status IN (?, ?, ?) AND owner_pid IS NOT ?",
                (*live, owner_pid),
            ).fetchall()
            dead = [row["id"] for row in rows if not _pid_alive(row["owner_pid"])]
            if not dead:
                return 0
            marks = ",".join("?" for _ in dead)
            connection.execute(
                f"UPDATE approvals SET status = 'expired' WHERE status = 'pending' AND run_id IN ({marks})",
                dead,
            )
            changed = connection.execute(
                f"UPDATE runs SET status = 'failed', updated_at = ?, "
                f"reason = CASE WHEN reason = '' THEN ? ELSE reason END WHERE id IN ({marks})",
                (_now(), "the process that owned this run exited before it finished", *dead),
            ).rowcount
        return int(changed or 0)

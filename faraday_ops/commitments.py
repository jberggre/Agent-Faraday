"""Commitments and reminders: a small SQLite ledger that survives a restart.

A promise made in chat is not a promise kept. Each row records what was said,
when it is due, where it came from and whether it has been delivered, so the
daemon can ask the question later without replaying a transcript. The file is
private to the owner and separate from `knowledge.db`, which has other writers.
"""
from __future__ import annotations

import contextlib
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod

OPEN = "open"
DONE = "done"
DISMISSED = "dismissed"
STATUSES = (OPEN, DONE, DISMISSED)
DEFAULT_SOURCE = "chat"
DEFAULT_DB_NAME = "commitments.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS commitments (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    due_at TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'chat',
    status TEXT NOT NULL DEFAULT 'open',
    notified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    closed_at TEXT NOT NULL DEFAULT ''
)
"""


def default_db_path(cfg: dict[str, Any] | None = None) -> Path:
    """The ledger beside the other databases; FARADAY_DATA_DIR still wins."""
    if cfg is None:
        try:
            cfg = config_mod.load()
        except config_mod.ConfigError:
            from . import paths

            return paths.home() / "data" / DEFAULT_DB_NAME
    return config_mod.data_dir(cfg) / DEFAULT_DB_NAME


@contextlib.contextmanager
def _connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=5.0)
    connection.row_factory = sqlite3.Row
    try:
        path.chmod(0o600)
    except OSError:
        pass
    try:
        connection.execute(SCHEMA)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_commitments_status_due "
            "ON commitments(status, due_at)"
        )
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def _parse_due(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _moment(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def _row(connection: sqlite3.Connection, commitment_id: str) -> dict[str, Any] | None:
    found = connection.execute(
        "SELECT * FROM commitments WHERE id = ?", (commitment_id,)
    ).fetchone()
    return dict(found) if found is not None else None


def add_commitment(
    db_path: Path,
    title: str,
    *,
    due_at: str = "",
    detail: str = "",
    source: str = DEFAULT_SOURCE,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Record one commitment and return the stored row."""
    clean_title = str(title).strip()
    if not clean_title:
        raise ValueError("title is required")
    commitment_id = f"cm-{uuid.uuid4().hex}"
    created_at = (now or datetime.now(UTC)).isoformat()
    with _connect(db_path) as connection:
        connection.execute(
            "INSERT INTO commitments "
            "(id, title, detail, due_at, source, status, notified, created_at, closed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 0, ?, '')",
            (
                commitment_id,
                clean_title,
                str(detail),
                str(due_at),
                str(source),
                OPEN,
                created_at,
            ),
        )
        stored = _row(connection, commitment_id)
    if stored is None:  # pragma: no cover - the insert above just made it
        raise RuntimeError(f"commitment {commitment_id!r} vanished after insert")
    return stored


def list_commitments(
    db_path: Path, *, status: str | None = OPEN, limit: int = 50
) -> list[dict[str, Any]]:
    """Recent commitments, newest first; `status=None` means every status."""
    if status is not None and status not in STATUSES:
        raise ValueError(f"unknown status {status!r}; expected one of {STATUSES}")
    bounded = max(0, int(limit))
    if bounded == 0:
        return []
    query = "SELECT * FROM commitments"
    parameters: list[Any] = []
    if status is not None:
        query += " WHERE status = ?"
        parameters.append(status)
    query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
    parameters.append(bounded)
    with _connect(db_path) as connection:
        rows = connection.execute(query, parameters).fetchall()
    return [dict(row) for row in rows]


def due_commitments(
    db_path: Path, *, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Open commitments whose non-empty due date is at or before `now` UTC."""
    moment = _moment(now)
    with _connect(db_path) as connection:
        rows = connection.execute(
            "SELECT * FROM commitments WHERE status = ? AND due_at != ''",
            (OPEN,),
        ).fetchall()
    found: list[tuple[datetime, dict[str, Any]]] = []
    for row in rows:
        when = _parse_due(row["due_at"])
        if when is not None and when <= moment:
            found.append((when, dict(row)))
    found.sort(key=lambda pair: (pair[0], pair[1]["created_at"], pair[1]["id"]))
    return [item for _, item in found]


def resolve_commitment(
    db_path: Path, commitment_id: str, *, status: str = DONE
) -> dict[str, Any]:
    """Close a commitment as done or dismissed; a missing id raises KeyError."""
    if status not in STATUSES:
        raise ValueError(f"unknown status {status!r}; expected one of {STATUSES}")
    closed_at = datetime.now(UTC).isoformat() if status != OPEN else ""
    with _connect(db_path) as connection:
        cursor = connection.execute(
            "UPDATE commitments SET status = ?, closed_at = ? WHERE id = ?",
            (status, closed_at, commitment_id),
        )
        if cursor.rowcount == 0:
            raise KeyError(commitment_id)
        stored = _row(connection, commitment_id)
    if stored is None:  # pragma: no cover - the update above just matched it
        raise KeyError(commitment_id)
    return stored


def mark_notified(db_path: Path, commitment_id: str) -> None:
    """Remember that a reminder was delivered; an unknown id is a no-op."""
    with _connect(db_path) as connection:
        connection.execute(
            "UPDATE commitments SET notified = 1 WHERE id = ?", (commitment_id,)
        )

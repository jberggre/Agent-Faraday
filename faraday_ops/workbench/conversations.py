"""Searchable metadata over canonical session JSON; never a second transcript."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import paths, session

MAX_SEARCH_TEXT = 4000
MAX_TITLE = 200
MAX_TAGS = 20


class ConversationError(RuntimeError):
    pass


AUTO_TITLE = 60


def _first_prompt_title(transcript: list[dict[str, Any]]) -> str:
    for message in transcript:
        if message.get("role") != "user":
            continue
        text = " ".join(str(message.get("content") or "").split())
        if text:
            return text if len(text) <= AUTO_TITLE else text[:AUTO_TITLE].rstrip() + "…"
    return ""


def _row(path: Path, record: dict[str, Any] | None, detail: str = "") -> dict[str, Any]:
    transcript = list((record or {}).get("transcript") or [])
    try:
        stamp = datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()
    except OSError:
        stamp = datetime.now(UTC).isoformat()
    title = str((record or {}).get("title") or "")[:MAX_TITLE]
    if not title.strip():
        # Nothing renames a session on its own, so every list showed "Untitled
        # conversation". The first thing the owner asked is the honest label.
        title = _first_prompt_title(transcript)
    raw_tags = (record or {}).get("tags") or []
    tags = (
        [str(tag) for tag in raw_tags if str(tag).strip()]
        if isinstance(raw_tags, list)
        else []
    )
    text = " ".join(
        [title, " ".join(tags), str((record or {}).get("cwd") or "")]
        + [str(message.get("content") or "") for message in transcript]
    )[:MAX_SEARCH_TEXT].casefold()
    return {
        "session_id": path.stem,
        "title": title,
        "tags": tags,
        "turns": sum(1 for message in transcript if message.get("role") == "user"),
        "cwd": str((record or {}).get("cwd") or ""),
        "updated_at": str((record or {}).get("updated_at") or stamp),
        "search_text": text,
        "available": 0 if detail else 1,
        "detail": detail,
    }


class ConversationIndex:
    def __init__(self, store: Any, sessions_dir: str | Path | None = None) -> None:
        self.store = store
        self.store.migrate()
        self.sessions_dir = (
            Path(sessions_dir).expanduser() if sessions_dir else paths.sessions_dir()
        )
        self._fts = self._enable_fts()

    def _enable_fts(self) -> bool:
        try:
            self.store.connection().execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS conversation_fts USING fts5(session_id UNINDEXED, body)"
            )
            return True
        except sqlite3.OperationalError:
            return False

    def rebuild(self) -> dict[str, Any]:
        files = sorted(self.sessions_dir.glob("fs-*.json"))
        rows = []
        for path in files:
            try:
                rows.append(
                    _row(
                        path,
                        session.load_session(path.stem, directory=self.sessions_dir),
                    )
                )
            except session.SessionError as exc:
                rows.append(_row(path, None, str(exc)))
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM conversation_index")
            if self._fts:
                connection.execute("DELETE FROM conversation_fts")
            for row in rows:
                self._insert(connection, row)
        return {
            "ok": True,
            "indexed": len(rows),
            "available": sum(row["available"] for row in rows),
        }

    def _insert(self, connection: sqlite3.Connection, row: dict[str, Any]) -> None:
        connection.execute(
            "INSERT INTO conversation_index (session_id, title, tags, turns, cwd, updated_at, search_text, available, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(session_id) DO UPDATE SET title=excluded.title, "
            "tags=excluded.tags, turns=excluded.turns, cwd=excluded.cwd, updated_at=excluded.updated_at, "
            "search_text=excluded.search_text, available=excluded.available, detail=excluded.detail",
            (
                row["session_id"],
                row["title"],
                json.dumps(row["tags"]),
                row["turns"],
                row["cwd"],
                row["updated_at"],
                row["search_text"],
                row["available"],
                row["detail"],
            ),
        )
        if self._fts:
            connection.execute(
                "DELETE FROM conversation_fts WHERE session_id = ?",
                (row["session_id"],),
            )
            if row["available"]:
                connection.execute(
                    "INSERT INTO conversation_fts (session_id, body) VALUES (?, ?)",
                    (row["session_id"], row["search_text"]),
                )

    @staticmethod
    def _public(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        result = dict(row)
        try:
            result["tags"] = json.loads(result.get("tags") or "[]")
        except (TypeError, ValueError):
            result["tags"] = []
        result["available"] = bool(result.get("available"))
        return result

    def search(self, query: str = "", limit: int = 30) -> list[dict[str, Any]]:
        limit = max(1, min(100, int(limit)))
        text = str(query or "").strip()
        connection = self.store.connection()
        if not text:
            rows = connection.execute(
                "SELECT * FROM conversation_index ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._public(row) for row in rows]
        if self._fts:
            try:
                rows = connection.execute(
                    "SELECT c.* FROM conversation_index c JOIN conversation_fts f ON c.session_id = f.session_id "
                    "WHERE f.body MATCH ? AND c.available = 1 ORDER BY c.updated_at DESC LIMIT ?",
                    (text, limit),
                ).fetchall()
                return [self._public(row) for row in rows]
            except sqlite3.OperationalError:
                pass
        rows = connection.execute(
            "SELECT * FROM conversation_index WHERE available = 1 AND search_text LIKE ? ORDER BY updated_at DESC LIMIT ?",
            (f"%{text.casefold()}%", limit),
        ).fetchall()
        return [self._public(row) for row in rows]

    def get(self, session_id: str) -> dict[str, Any]:
        row = (
            self.store.connection()
            .execute(
                "SELECT * FROM conversation_index WHERE session_id = ?",
                (str(session_id),),
            )
            .fetchone()
        )
        if row is None:
            return {
                "session_id": session_id,
                "available": False,
                "detail": "session is not indexed",
            }
        result = self._public(row)
        if not result["available"]:
            return result
        try:
            result["record"] = session.load_session(
                session_id, directory=self.sessions_dir
            )
        except session.SessionError as exc:
            result["available"] = False
            result["detail"] = str(exc)
        return result

    def _change(self, session_id: str, **changes: Any) -> dict[str, Any]:
        try:
            record = session.load_session(session_id, directory=self.sessions_dir)
        except session.SessionError as exc:
            raise ConversationError(str(exc)) from exc
        record.update(changes)
        record["updated_at"] = datetime.now(UTC).isoformat()
        session.save_session(record, directory=self.sessions_dir)
        row = _row(
            session.session_path(session_id, directory=self.sessions_dir), record
        )
        with self.store.transaction() as connection:
            self._insert(connection, row)
        return self._public(row)

    def index(self, session_id: str) -> dict[str, Any]:
        """Index one canonical session without rescanning the whole directory."""
        try:
            record = session.load_session(session_id, directory=self.sessions_dir)
        except session.SessionError as exc:
            raise ConversationError(str(exc)) from exc
        row = _row(
            session.session_path(session_id, directory=self.sessions_dir), record
        )
        with self.store.transaction() as connection:
            self._insert(connection, row)
        return self._public(row)

    def rename(self, session_id: str, title: str) -> dict[str, Any]:
        clean = str(title or "").strip()
        if not clean or len(clean) > MAX_TITLE:
            raise ConversationError(f"title must be 1-{MAX_TITLE} characters")
        return self._change(session_id, title=clean)

    def tag(self, session_id: str, tags: list[str]) -> dict[str, Any]:
        if not isinstance(tags, list) or len(tags) > MAX_TAGS:
            raise ConversationError(
                f"tags must be a list of at most {MAX_TAGS} strings"
            )
        clean = list(
            dict.fromkeys(str(tag).strip() for tag in tags if str(tag).strip())
        )
        return self._change(session_id, tags=clean)

    def export(self, session_id: str, fmt: str = "markdown") -> dict[str, Any]:
        try:
            record = session.load_session(session_id, directory=self.sessions_dir)
        except session.SessionError as exc:
            raise ConversationError(str(exc)) from exc
        kind = str(fmt or "markdown").lower()
        if kind in ("md", "markdown"):
            lines = [f"# {record.get('title') or session_id}", ""]
            for message in record.get("transcript") or []:
                lines += [
                    f"## {message.get('role', 'message')}",
                    "",
                    str(message.get("content") or ""),
                    "",
                ]
            return {
                "ok": True,
                "filename": f"{session_id}.md",
                "media_type": "text/markdown",
                "text": "\n".join(lines),
            }
        if kind == "json":
            return {
                "ok": True,
                "filename": f"{session_id}.json",
                "media_type": "application/json",
                "text": json.dumps(record, indent=2, default=str),
            }
        raise ConversationError("format must be markdown or json")

    def trash(self, session_id: str, *, confirm: str) -> dict[str, Any]:
        if str(confirm) != str(session_id):
            raise ConversationError(
                "trash requires typed confirmation of the session id"
            )
        try:
            source = session.session_path(session_id, directory=self.sessions_dir)
        except session.SessionError as exc:
            raise ConversationError(str(exc)) from exc
        target_dir = paths.workbench_trash_dir() / "sessions"
        target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if any(target_dir.glob(f"{session_id}-*.json")):
            raise ConversationError(f"session {session_id} is already trashed")
        if not source.is_file():
            raise ConversationError(f"no session {session_id} at {source}")
        target = (
            target_dir
            / f"{session_id}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}.json"
        )
        source.replace(target)
        with self.store.transaction() as connection:
            connection.execute(
                "UPDATE conversation_index SET available = 0, detail = ? WHERE session_id = ?",
                ("trashed", session_id),
            )
        with (paths.log_file("workbench-audit.jsonl")).open(
            "a", encoding="utf-8"
        ) as handle:
            handle.write(
                json.dumps(
                    {
                        "action": "conversation.trash",
                        "session_id": session_id,
                        "to": str(target),
                    }
                )
                + "\n"
            )
        return {"ok": True, "trashed_to": str(target)}

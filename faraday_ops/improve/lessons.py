"""What measured trials taught, kept without a model writing a word of it."""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import store as store_mod
from .trial import TrialResult

MAX_LESSONS = 200
MAX_PROMPT_LESSONS = 6
MAX_PROMPT_CHARS = 2400
RETIRE_AFTER = 6

_VERDICTS = {
    "measured improvement": "helped",
    "not clearly better": "no_effect",
    "measure did not pass after the change": "no_effect",
    "a check regressed": "hurt",
    "measure failed after the change": "hurt",
}
_OUTCOMES = {"applied": "kept", "undone": "undone", "never": "refused"}
_OWNER_WORDS = {
    "kept": "the owner kept it",
    "undone": "the owner undid it: do not repeat",
    "refused": "the owner said never: do not repeat",
}
_WHITESPACE = re.compile(r"\s+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def verdict(reason: str) -> str:
    """Return the measured verdict for a trial reason, or an empty string."""
    return _VERDICTS.get(str(reason or ""), "")


def _text(value: Any) -> str:
    plain = _CONTROL.sub(" ", "" if value is None else str(value))
    plain = plain.replace("<<<", " ").replace(">>>", " ")
    return store_mod._clean(_WHITESPACE.sub(" ", plain).strip())[:240]


def _field(value: Any) -> str:
    """Text inside a line, without the marks that separate the line's fields."""
    return _text(value).replace("|", "/").replace(";", ",")


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _shown_number(value: Any) -> str:
    number = _number(value)
    return "" if number is None else f"{number:g}"


def _moment(value: datetime | None) -> datetime:
    moment = value or datetime.now(UTC)
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _files(plan: dict, result: TrialResult) -> list[str]:
    raw = getattr(result, "files", None) or plan.get("files") or ()
    if isinstance(raw, str):
        raw = (raw,)
    cleaned: list[str] = []
    for item in raw:
        name = _text(item)
        if name and name not in cleaned:
            cleaned.append(name)
    return cleaned[:8]


def _lesson_id(project: str, kind: str, tried: str, result_verdict: str) -> str:
    payload = json.dumps(
        [project, kind, tried.casefold(), result_verdict],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _decode_files(value: Any) -> list[str]:
    try:
        loaded = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return [_text(item) for item in loaded if isinstance(item, str)] if isinstance(loaded, list) else []


def _row(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    result["files"] = _decode_files(result.get("files"))
    return result


def lines(lessons: list[dict[str, Any]]) -> str:
    """Render lessons as bounded data lines, one per row."""
    said: list[str] = []
    for lesson in lessons:
        date = _text(lesson.get("last_at"))[:10]
        times = int(lesson.get("times") or 1)
        tried = _field(lesson.get("tried"))
        files = ", ".join(_field(name) for name in lesson.get("files") or [])
        result_verdict = _text(lesson.get("verdict"))
        reason = _text(lesson.get("reason"))
        before = _shown_number(lesson.get("before"))
        after = _shown_number(lesson.get("after"))
        if result_verdict == "helped" and before and after:
            result_text = f"helped ({before} -> {after})"
        else:
            result_text = result_verdict or "unknown"
            if reason:
                result_text += f" ({reason})"
        line = f"- [{date}, seen {times}x] tried: {tried} | files: {files} | result: {result_text}"
        first_failure = _field(lesson.get("first_failure"))
        if first_failure:
            line += f"; first try: {first_failure}"
        owner_words = _OWNER_WORDS.get(_text(lesson.get("outcome")), "")
        if owner_words:
            line += f"; {owner_words}"
        said.append(line)
    return "\n".join(said)


class LessonStore:
    """SQLite-backed record of measured attempts, private until asked for."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path).expanduser()

    @contextlib.contextmanager
    def _open(self, *, create: bool = False):
        if not create and not self.path.is_file():
            yield None
            return
        if create:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # SQLite gives its side files the database's own permissions.
            os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))
            os.chmod(self.path, 0o600)
        connection = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            connection.row_factory = sqlite3.Row
            if create:
                connection.execute("PRAGMA journal_mode=WAL")
            ready = create or connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lessons'"
            ).fetchone()
            yield connection if ready else None  # an empty file is what a crash while creating it leaves
        finally:
            connection.close()

    @contextlib.contextmanager
    def _read(self):
        with self._open() as connection:
            yield connection

    @contextlib.contextmanager
    def _write(self, *, create: bool = False):
        with self._open(create=create) as connection:
            if connection is None:
                yield None
                return
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    @staticmethod
    def _initialize(connection: sqlite3.Connection) -> None:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS lessons (
                id TEXT PRIMARY KEY,
                project TEXT NOT NULL,
                kind TEXT NOT NULL,
                cause TEXT NOT NULL,
                tried TEXT NOT NULL,
                files TEXT NOT NULL DEFAULT '[]',
                verdict TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                before REAL,
                after REAL,
                first_failure TEXT NOT NULL DEFAULT '',
                opportunity_id TEXT NOT NULL DEFAULT '',
                outcome TEXT NOT NULL DEFAULT '',
                private INTEGER NOT NULL DEFAULT 0,
                times INTEGER NOT NULL DEFAULT 1,
                shown INTEGER NOT NULL DEFAULT 0,
                shown_ok INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                last_at TEXT NOT NULL
            )"""
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS lessons_project_kind ON lessons(project, kind, last_at)"
        )

    def record(
        self,
        item: dict[str, Any],
        plan: dict[str, Any],
        result: TrialResult,
        *,
        first_failure: str = "",
        now: datetime | None = None,
    ) -> str:
        """Save one measured attempt; return its id, or an empty string."""
        result_verdict = verdict(result.reason)
        if not result_verdict:
            return ""
        moment = _moment(now).isoformat()
        project = store_mod._canonical_project(item.get("project") or "")
        kind = _text(item.get("kind"))
        cause = _text(item.get("cause"))
        tried = _text(plan.get("chosen"))
        lesson_id = _lesson_id(project, kind, tried, result_verdict)
        names = json.dumps(_files(plan, result), sort_keys=True, separators=(",", ":"))
        reason = _text(result.reason)
        first = _text(first_failure)
        opportunity_id = _text(item.get("id"))
        private = int(bool(item.get("local_only")))
        before = _number(result.before)
        after = _number(result.after)
        with self._write(create=True) as connection:
            assert connection is not None
            self._initialize(connection)
            old = connection.execute(
                "SELECT last_at, private, first_failure FROM lessons WHERE id=?", (lesson_id,)
            ).fetchone()
            if old is None:
                connection.execute(
                    "INSERT INTO lessons (id, project, kind, cause, tried, files, verdict, reason, "
                    "before, after, first_failure, opportunity_id, private, created_at, last_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        lesson_id, project, kind, cause, tried, names, result_verdict, reason,
                        before, after, first, opportunity_id, private, moment, moment,
                    ),
                )
            else:
                connection.execute(
                    "UPDATE lessons SET cause=?, tried=?, files=?, verdict=?, reason=?, before=?, "
                    "after=?, first_failure=CASE WHEN first_failure!='' THEN first_failure ELSE ? END, "
                    "opportunity_id=?, private=MAX(private, ?), times=times+1, last_at=? WHERE id=?",
                    (
                        cause, tried, names, result_verdict, reason, before, after, first,
                        opportunity_id, private, max(str(old["last_at"]), moment), lesson_id,
                    ),
                )
            excess = connection.execute(
                "SELECT id FROM lessons WHERE project=? ORDER BY last_at DESC, id DESC "
                "LIMIT -1 OFFSET ?",
                (project, MAX_LESSONS),
            ).fetchall()
            if excess:
                connection.executemany(
                    "DELETE FROM lessons WHERE id=?", ((row["id"],) for row in excess)
                )
        return lesson_id

    def refresh(self, store: Any) -> None:
        """Copy the owner's latest decision onto lessons already saved."""
        with self._read() as connection:
            if connection is None:
                return
            rows = connection.execute(
                "SELECT id, opportunity_id, outcome FROM lessons WHERE opportunity_id!=''"
            ).fetchall()
        updates: list[tuple[str, str]] = []
        for row in rows:
            opportunity = store.get(row["opportunity_id"])
            if opportunity is None:
                continue
            outcome = _OUTCOMES.get(_text(opportunity.get("state")), "")
            if outcome and outcome != row["outcome"]:
                updates.append((outcome, row["id"]))
        if not updates:
            return
        with self._write() as connection:
            if connection is not None:
                connection.executemany("UPDATE lessons SET outcome=? WHERE id=?", updates)

    def pick(
        self,
        project: str,
        kind: str,
        *,
        cause: str = "",
        private: bool = False,
    ) -> list[dict[str, Any]]:
        """Return the few lessons that match this project, kind and privacy."""
        canonical = store_mod._canonical_project(project)
        with self._read() as connection:
            if connection is None:
                return []
            rows = connection.execute(
                "SELECT * FROM lessons WHERE project=? AND kind=? AND private<=? "
                "AND (shown<? OR shown_ok>0) ORDER BY last_at DESC, id",
                (canonical, _text(kind), int(bool(private)), RETIRE_AFTER),
            ).fetchall()
        wanted = _text(cause)
        root = Path(canonical)
        found = [row for row in (_row(row) for row in rows) if _has_file(root, row["files"])]
        found.sort(key=lambda row: row["last_at"], reverse=True)
        found.sort(key=lambda row: row["cause"] != wanted)
        chosen: list[dict[str, Any]] = []
        helped = [row for row in found if row["verdict"] == "helped"][:3]
        others = [row for row in found if row["verdict"] != "helped"][:3]
        for row in (*helped, *others, *found):
            if len(chosen) >= MAX_PROMPT_LESSONS:
                break
            if row["id"] not in {item["id"] for item in chosen}:
                chosen.append(row)
        while chosen and len(lines(chosen)) > MAX_PROMPT_CHARS:
            chosen.pop()
        return chosen

    def mark_shown(self, ids: list[str], *, ok: bool) -> None:
        """Count a lesson as shown, and as successful only when ok is true."""
        if not ids:
            return
        unique = list(dict.fromkeys(_text(item) for item in ids if _text(item)))
        if not unique:
            return
        with self._write() as connection:
            if connection is not None:
                connection.executemany(
                    "UPDATE lessons SET shown=shown+1, shown_ok=shown_ok+? WHERE id=?",
                    [(int(bool(ok)), item) for item in unique],
                )

    def list(self, project: str | None = None) -> list[dict[str, Any]]:
        """List saved lessons newest first, optionally for one project."""
        with self._read() as connection:
            if connection is None:
                return []
            if project is None:
                rows = connection.execute("SELECT * FROM lessons ORDER BY last_at DESC, id").fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM lessons WHERE project=? ORDER BY last_at DESC, id",
                    (store_mod._canonical_project(project),),
                ).fetchall()
        return [_row(row) for row in rows]

    def forget(self, lesson_id: str) -> bool:
        """Delete one lesson; report whether it was there."""
        with self._write() as connection:
            if connection is None:
                return False
            cursor = connection.execute("DELETE FROM lessons WHERE id=?", (_text(lesson_id),))
            return cursor.rowcount > 0


def _has_file(root: Path, files: list[str]) -> bool:
    try:
        resolved = root.resolve()
    except (OSError, RuntimeError):
        return False
    for name in files:
        if not name or Path(name).is_absolute() or ".." in Path(name).parts:
            continue
        candidate = root / name
        try:
            if candidate.resolve().is_relative_to(resolved) and candidate.exists():
                return True
        except (OSError, RuntimeError):
            continue
    return False

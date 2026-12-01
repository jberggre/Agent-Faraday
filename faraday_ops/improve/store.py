"""Durable, evidence-backed improvement opportunities."""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 4
HISTORY_LIMIT = 40
CLOSED_LIMIT = 500
MAX_EVIDENCE_CHARS = 400_000
LEASE_MINUTES = 15
DECLINED_DAYS = 60
READY_DAYS = 30
APPROVAL_MINUTES = 10
BACKOFF_DAYS = (1, 7, 30)

_ACTIVE = ("seen", "researched", "planned", "tested")
_VALID_TARGETS = {
    "researched",
    "planned",
    "tested",
    "ready",
    "declined",
    "never",
    "failed",
    "undone",
}
_TRANSITIONS = {
    "seen": {"researched"},
    "researched": {"planned"},
    "planned": {"tested"},
    "tested": {"ready"},
}
_SECRET_KEY = re.compile(
    r"(?:secret|token|password|api[_-]?key|private[_-]?key|credential)", re.IGNORECASE
)
_SECRET_TEXT = re.compile(
    r"(?i)\b(?:bearer\s+)?(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9_]{20,})\b"
)


class StoreError(RuntimeError):
    """The opportunity database could not be read or changed safely."""


class TransitionError(ValueError):
    """An opportunity cannot make the requested state transition."""


class EvidenceError(ValueError):
    """Evidence does not support a tested or ready opportunity."""


class ApprovalError(ValueError):
    """An owner approval is missing, expired, used, or belongs to another row."""


def _moment(value: datetime | None) -> datetime:
    parsed = value or datetime.now(UTC)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _stamp(value: datetime) -> str:
    return _moment(value).isoformat()


def _canonical_project(project: str | os.PathLike[str]) -> str:
    return str(Path(project).expanduser().resolve())


def _clean(value: Any, *, key: str = "", depth: int = 0) -> Any:
    if depth > 12:
        return "[truncated]"
    if key and _SECRET_KEY.search(key) and not key.lower().endswith("_file"):
        return "[redacted]"
    if isinstance(value, dict):
        return {
            str(child_key)[:120]: _clean(child, key=str(child_key), depth=depth + 1)
            for child_key, child in list(value.items())[:100]
        }
    if isinstance(value, (list, tuple)):
        return [_clean(child, key=key, depth=depth + 1) for child in list(value)[:100]]
    if isinstance(value, str):
        limit = 380_000 if key == "diff" else 3_000
        return _SECRET_TEXT.sub("[redacted]", value[:limit])
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:3_000]


def _json_bound(value: Any, limit: int) -> str:
    cleaned = _clean(value)
    encoded = json.dumps(cleaned, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    if len(encoded) <= limit:
        return encoded
    if isinstance(cleaned, dict):
        bounded: dict[str, Any] = {}
        for key, child in cleaned.items():
            candidate = {**bounded, key: child}
            text = json.dumps(candidate, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
            if len(text) > limit - 32:
                bounded[key] = "[truncated]"
                break
            bounded = candidate
        encoded = json.dumps(bounded, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    if len(encoded) > limit:
        encoded = json.dumps({"truncated": True}, separators=(",", ":"))
    return encoded


def _decode(value: str, fallback: Any) -> Any:
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


class OpportunityStore:
    """SQLite-backed queue with process-safe transitions and leases."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        clock: Any = None,
    ) -> None:
        self.path = Path(path).expanduser()
        self.clock = clock or (lambda: datetime.now(UTC))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        try:
            connection = sqlite3.connect(
                self.path, timeout=10, isolation_level=None, check_same_thread=False
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout=10000")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA foreign_keys=ON")
        except sqlite3.Error as exc:
            raise StoreError(f"cannot open opportunity database {self.path}: {exc}") from exc
        with contextlib.suppress(OSError):
            os.chmod(self.path, 0o600)
        return connection

    @contextlib.contextmanager
    def _transaction(self):
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        try:
            with self._transaction() as connection:
                version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                if version > SCHEMA_VERSION:
                    raise StoreError(
                        f"unknown opportunity schema version {version}; "
                        f"this code supports {SCHEMA_VERSION}"
                    )
                if version == 0:
                    statements = (
                        """CREATE TABLE opportunities (
                            id TEXT PRIMARY KEY,
                            project TEXT NOT NULL,
                            kind TEXT NOT NULL,
                            fingerprint TEXT NOT NULL UNIQUE,
                            title TEXT NOT NULL,
                            evidence TEXT NOT NULL,
                            state TEXT NOT NULL,
                            score REAL NOT NULL DEFAULT 0,
                            weight REAL NOT NULL DEFAULT 1,
                            local_only INTEGER NOT NULL DEFAULT 0,
                            created_at TEXT NOT NULL,
                            updated_at TEXT NOT NULL,
                            lease_owner TEXT,
                            lease_until TEXT,
                            attempts INTEGER NOT NULL DEFAULT 0,
                            not_before TEXT,
                            history TEXT NOT NULL DEFAULT '[]',
                            ready_at TEXT,
                            card TEXT NOT NULL DEFAULT '{}'
                        )""",
                        "CREATE INDEX opportunities_queue "
                        "ON opportunities(state, not_before, score DESC)",
                        "CREATE INDEX opportunities_project_state "
                        "ON opportunities(project, state)",
                        """CREATE TABLE project_attention (
                            project TEXT PRIMARY KEY,
                            last_at TEXT NOT NULL,
                            weight REAL NOT NULL DEFAULT 1
                        )""",
                        """CREATE TABLE approvals (
                            token_hash TEXT PRIMARY KEY,
                            opportunity_id TEXT NOT NULL REFERENCES opportunities(id)
                                ON DELETE CASCADE,
                            expires_at TEXT NOT NULL,
                            used_at TEXT
                        )""",
                        "CREATE INDEX approvals_opportunity ON approvals(opportunity_id)",
                        """CREATE TABLE improvement_journal (
                            journal_key TEXT PRIMARY KEY,
                            id TEXT NOT NULL REFERENCES opportunities(id)
                                ON DELETE CASCADE,
                            project TEXT NOT NULL,
                            owner_ref TEXT NOT NULL,
                            old_commit TEXT NOT NULL,
                            new_commit TEXT NOT NULL,
                            files TEXT NOT NULL,
                            kind TEXT NOT NULL CHECK(kind IN ('apply', 'undo')),
                            owner_token_consumed INTEGER NOT NULL DEFAULT 0,
                            process_id INTEGER NOT NULL,
                            code_running INTEGER NOT NULL DEFAULT 1,
                            created_ns INTEGER NOT NULL,
                            aux_ref TEXT,
                            status TEXT NOT NULL DEFAULT 'pending'
                        )""",
                        "CREATE INDEX improvement_journal_status "
                        "ON improvement_journal(status, project)",
                    )
                    for statement in statements:
                        connection.execute(statement)
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version == 1:
                    connection.execute(
                        "ALTER TABLE opportunities ADD COLUMN card TEXT NOT NULL DEFAULT '{}'"
                    )
                    self._create_journal(connection)
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version == 2:
                    self._create_journal(connection)
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version == 3:
                    connection.execute(
                        "ALTER TABLE improvement_journal ADD COLUMN "
                        "owner_token_consumed INTEGER NOT NULL DEFAULT 0"
                    )
                    connection.execute(
                        "UPDATE improvement_journal SET owner_token_consumed=1 "
                        "WHERE kind='apply'"
                    )
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except sqlite3.Error as exc:
            raise StoreError(f"cannot initialize opportunity database {self.path}: {exc}") from exc

    @staticmethod
    def _create_journal(connection: sqlite3.Connection) -> None:
        connection.execute(
            """CREATE TABLE improvement_journal (
                journal_key TEXT PRIMARY KEY,
                id TEXT NOT NULL REFERENCES opportunities(id)
                    ON DELETE CASCADE,
                project TEXT NOT NULL,
                owner_ref TEXT NOT NULL,
                old_commit TEXT NOT NULL,
                new_commit TEXT NOT NULL,
                files TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('apply', 'undo')),
                owner_token_consumed INTEGER NOT NULL DEFAULT 0,
                process_id INTEGER NOT NULL,
                code_running INTEGER NOT NULL DEFAULT 1,
                created_ns INTEGER NOT NULL,
                aux_ref TEXT,
                status TEXT NOT NULL DEFAULT 'pending'
            )"""
        )
        connection.execute(
            "CREATE INDEX improvement_journal_status "
            "ON improvement_journal(status, project)"
        )

    def _now(self, value: datetime | None = None) -> datetime:
        return _moment(value or self.clock())

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        result = dict(row)
        result["ok"] = True
        result["local_only"] = bool(result.get("local_only", 0))
        result["evidence"] = _decode(result.get("evidence", "{}"), {})
        result["history"] = _decode(result.get("history", "[]"), [])
        result["card"] = _decode(result.get("card", "{}"), {})
        return result

    @staticmethod
    def _history(row: sqlite3.Row) -> list[dict[str, Any]]:
        return _decode(row["history"], [])

    def _record(
        self,
        connection: sqlite3.Connection,
        row: sqlite3.Row,
        target: str,
        why: str,
        moment: datetime,
        *,
        evidence: Any = None,
    ) -> dict[str, Any]:
        history = self._history(row)
        history.append(
            {
                "at": _stamp(moment),
                "from": str(row["state"]),
                "to": target,
                "why": str(why).strip()[:500],
            }
        )
        history = history[-HISTORY_LIMIT:]
        if evidence is None:
            evidence_json = str(row["evidence"])
        else:
            # Measurements are added to what the scan saw, so a return can be recognised.
            seen = _decode(row["evidence"], {})
            merged = {**evidence, **{k: v for k, v in seen.items() if k not in evidence}} if (
                isinstance(evidence, dict) and isinstance(seen, dict)
            ) else evidence
            evidence_json = _json_bound(merged, MAX_EVIDENCE_CHARS)
        attempts = int(row["attempts"])
        not_before: str | None = row["not_before"]
        if target == "failed":
            attempts += 1
            if attempts > len(BACKOFF_DAYS):
                target = "blocked"
                history[-1]["to"] = target
                history[-1]["why"] = "asks the owner"
                not_before = None
            else:
                not_before = _stamp(moment + timedelta(days=BACKOFF_DAYS[attempts - 1]))
        ready_at = _stamp(moment) if target == "ready" else (
            None if target == "planned" else row["ready_at"]
        )
        connection.execute(
            "UPDATE opportunities SET state=?, evidence=?, updated_at=?, attempts=?, "
            "not_before=?, history=?, ready_at=?, lease_owner=NULL, lease_until=NULL "
            "WHERE id=?",
            (
                target,
                evidence_json,
                _stamp(moment),
                attempts,
                not_before,
                json.dumps(history, sort_keys=True, separators=(",", ":")),
                ready_at,
                row["id"],
            ),
        )
        updated = connection.execute(
            "SELECT * FROM opportunities WHERE id=?", (row["id"],)
        ).fetchone()
        return self._row(updated) or {}

    def add(
        self,
        project: str | os.PathLike[str],
        kind: str,
        title: str,
        *,
        cause: str,
        evidence: Any = None,
        score: float = 0,
        weight: float = 1,
        local_only: bool = False,
    ) -> dict[str, Any]:
        canonical = _canonical_project(project)
        cause_key = str(cause or "").strip()
        if not cause_key:
            raise ValueError("cause must not be empty")
        chosen_kind = str(kind or "").strip()
        if not chosen_kind:
            raise ValueError("kind must not be empty")
        try:
            chosen_score = float(score)
            chosen_weight = max(0.0, float(weight))
        except (TypeError, ValueError) as exc:
            raise ValueError("score and weight must be numbers") from exc
        if not math.isfinite(chosen_score) or not math.isfinite(chosen_weight):
            raise ValueError("score and weight must be finite")
        fingerprint = hashlib.sha256(
            f"{canonical}\0{chosen_kind}\0{cause_key}".encode("utf-8")
        ).hexdigest()
        moment = self._now()
        now_text = _stamp(moment)
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM opportunities WHERE fingerprint=?", (fingerprint,)
            ).fetchone()
            if row is not None:
                state = str(row["state"])
                reopen = self._reopen_reason(row, evidence, moment)
                if reopen is None and state in {"never", "blocked", "declined", "failed", "applied"}:
                    result = self._row(row) or {}
                    result["duplicate"] = True
                    return result
                # A private project never loses its mark because one scan did not know.
                private = int(bool(local_only) or bool(row["local_only"]))
                if reopen is not None:
                    history = self._history(row)
                    history.append({"at": now_text, "from": state, "to": "seen", "why": reopen})
                    connection.execute(
                        "UPDATE opportunities SET state='seen', title=?, evidence=?, score=?, "
                        "weight=?, local_only=?, updated_at=?, history=?, attempts=?, "
                        "not_before=NULL WHERE id=?",
                        (
                            str(title)[:500],
                            _json_bound(evidence or {}, MAX_EVIDENCE_CHARS),
                            chosen_score,
                            chosen_weight,
                            private,
                            now_text,
                            json.dumps(history[-HISTORY_LIMIT:], sort_keys=True),
                            int(row["attempts"]) if state == "failed" else 0,
                            row["id"],
                        ),
                    )
                else:
                    # Past "seen" the evidence holds measurements a new scan must not erase.
                    kept = (
                        _json_bound(evidence or {}, MAX_EVIDENCE_CHARS)
                        if state == "seen"
                        else str(row["evidence"])
                    )
                    connection.execute(
                        "UPDATE opportunities SET title=?, evidence=?, score=?, weight=?, "
                        "local_only=?, updated_at=? WHERE id=?",
                        (str(title)[:500], kept, chosen_score, chosen_weight, private, now_text, row["id"]),
                    )
                updated = connection.execute(
                    "SELECT * FROM opportunities WHERE id=?", (row["id"],)
                ).fetchone()
                result = self._row(updated) or {}
                result["duplicate"] = True
                return result

            opportunity_id = secrets.token_urlsafe(12)
            connection.execute(
                "INSERT INTO opportunities "
                "(id, project, kind, fingerprint, title, evidence, state, score, weight, "
                "local_only, created_at, updated_at, history) "
                "VALUES (?, ?, ?, ?, ?, ?, 'seen', ?, ?, ?, ?, ?, '[]')",
                (
                    opportunity_id,
                    canonical,
                    chosen_kind,
                    fingerprint,
                    str(title)[:500],
                    _json_bound(evidence or {}, MAX_EVIDENCE_CHARS),
                    chosen_score,
                    chosen_weight,
                    int(bool(local_only)),
                    now_text,
                    now_text,
                ),
            )
            result = self._row(
                connection.execute(
                    "SELECT * FROM opportunities WHERE id=?", (opportunity_id,)
                ).fetchone()
            ) or {}
            result["duplicate"] = False
            return result

    @staticmethod
    def _reopen_reason(row: sqlite3.Row, evidence: Any, moment: datetime) -> str | None:
        """Why a closed row should be looked at again, or None."""
        state = str(row["state"])
        if state == "declined":
            closed = _moment(datetime.fromisoformat(row["updated_at"]))
            if moment >= closed + timedelta(days=DECLINED_DAYS):
                return "declined quiet period elapsed"
        elif state == "failed":
            until = row["not_before"]
            if not until or moment >= _moment(datetime.fromisoformat(until)):
                return "retry window elapsed"
        elif state == "applied" and isinstance(evidence, dict):
            known = _decode(row["evidence"], {}).get("ids") or []
            if set(map(str, evidence.get("ids") or [])) - set(map(str, known)):
                return "the problem came back after it was fixed"
        return None

    def get(self, opportunity_id: str) -> dict[str, Any] | None:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT * FROM opportunities WHERE id=?", (str(opportunity_id),)
            ).fetchone()
            return self._row(row)
        except sqlite3.Error as exc:
            raise StoreError(f"cannot read opportunity {opportunity_id!r}: {exc}") from exc
        finally:
            connection.close()

    def list(
        self,
        *,
        state: str | None = None,
        project: str | os.PathLike[str] | None = None,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        values: list[Any] = []
        if state is not None:
            clauses.append("state=?")
            values.append(state)
        if project is not None:
            clauses.append("project=?")
            values.append(_canonical_project(project))
        if kind is not None:
            clauses.append("kind=?")
            values.append(kind)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT * FROM opportunities" + where + " ORDER BY score DESC, created_at, id",
                values,
            ).fetchall()
            return [self._row(row) or {} for row in rows]
        except sqlite3.Error as exc:
            raise StoreError(f"cannot list opportunities: {exc}") from exc
        finally:
            connection.close()

    def advance(
        self,
        opportunity_id: str,
        to: str,
        why: str,
        evidence: Any = None,
        *,
        worker: str | None = None,
    ) -> dict[str, Any]:
        target = str(to or "").strip()
        explanation = str(why or "").strip()
        if not explanation:
            raise TransitionError("why must not be empty")
        if target == "applied":
            raise TransitionError("only apply_by_owner can mark an opportunity applied")
        if target not in _VALID_TARGETS:
            raise TransitionError(f"unknown opportunity state {target!r}")
        if target == "undone":
            raise TransitionError("only undo may mark an opportunity undone")
        moment = self._now()
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM opportunities WHERE id=?", (str(opportunity_id),)
            ).fetchone()
            if row is None:
                raise TransitionError(f"no opportunity {opportunity_id!r}")
            if worker is not None and (
                row["lease_owner"] != worker
                or not row["lease_until"]
                or _moment(datetime.fromisoformat(row["lease_until"])) <= moment
            ):
                raise TransitionError(f"{worker!r} no longer holds this opportunity")
            state = str(row["state"])
            allowed = target in _TRANSITIONS.get(state, set())
            allowed = allowed or (
                target == "failed"
                and state in {*_ACTIVE, "ready"}
            )
            allowed = allowed or (
                target == "declined" and state in {*_ACTIVE, "ready", "failed", "blocked"}
            )
            allowed = allowed or (
                target == "never" and state not in {"applied", "never"}
            )
            if not allowed:
                raise TransitionError(f"cannot move an opportunity from {state!r} to {target!r}")
            if target in {"tested", "ready"}:
                self._validate_evidence(evidence)
            if target == "ready":
                project_ready = connection.execute(
                    "SELECT COUNT(*) FROM opportunities WHERE state='ready' AND project=?",
                    (row["project"],),
                ).fetchone()[0]
                total_ready = connection.execute(
                    "SELECT COUNT(*) FROM opportunities WHERE state='ready'"
                ).fetchone()[0]
                if project_ready >= 3 or total_ready >= 12:
                    return self._row(row) or {}
            return self._record(
                connection,
                row,
                target,
                explanation,
                moment,
                evidence=evidence if evidence is not None else None,
            )

    def save_card(self, opportunity_id: str, card: dict[str, Any]) -> dict[str, Any]:
        """Store the bounded, hash-checked card separately from short scan evidence."""
        encoded = json.dumps(card, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        if len(encoded.encode("utf-8")) > 440 * 1024:
            raise EvidenceError("improvement card is over its storage limit")
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT state FROM opportunities WHERE id=?", (str(opportunity_id),)
            ).fetchone()
            if row is None or row["state"] not in {"tested", "ready", "applied", "undone"}:
                raise TransitionError("only a tested or closed opportunity can store a card")
            connection.execute(
                "UPDATE opportunities SET card=?, updated_at=? WHERE id=?",
                (encoded, _stamp(self._now()), str(opportunity_id)),
            )
            updated = connection.execute(
                "SELECT * FROM opportunities WHERE id=?", (str(opportunity_id),)
            ).fetchone()
            return self._row(updated) or {}

    def mark_undone(self, opportunity_id: str, why: str) -> dict[str, Any]:
        """Record a completed filesystem undo; generic transitions cannot do this."""
        explanation = str(why or "").strip()
        if not explanation:
            raise TransitionError("why must not be empty")
        moment = self._now()
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM opportunities WHERE id=?", (str(opportunity_id),)
            ).fetchone()
            if row is None or row["state"] != "applied":
                raise TransitionError("only an applied opportunity can be undone")
            return self._record(connection, row, "undone", explanation, moment)

    @staticmethod
    def _validate_evidence(evidence: Any) -> None:
        if not isinstance(evidence, dict):
            raise EvidenceError("tested and ready require measurement evidence")
        before = evidence.get("before")
        after = evidence.get("after")
        numeric = (
            isinstance(before, (int, float))
            and not isinstance(before, bool)
            and math.isfinite(float(before))
            and isinstance(after, (int, float))
            and not isinstance(after, bool)
            and math.isfinite(float(after))
            and before != after
        )
        test = str(evidence.get("test") or "").strip()
        named_test = (
            bool(test)
            and evidence.get("failed_before") is True
            and evidence.get("passed_after") is True
        )
        if not numeric and not named_test:
            raise EvidenceError(
                "evidence needs different numeric before/after values or a named "
                "test that failed before and passed after"
            )

    def issue_approval(self, opportunity_id: str) -> str:
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        moment = self._now()
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT state FROM opportunities WHERE id=?", (str(opportunity_id),)
            ).fetchone()
            if row is None or row["state"] != "ready":
                raise ApprovalError("only a ready opportunity can receive owner approval")
            connection.execute(
                "INSERT INTO approvals (token_hash, opportunity_id, expires_at) VALUES (?, ?, ?)",
                (
                    digest,
                    str(opportunity_id),
                    _stamp(moment + timedelta(minutes=APPROVAL_MINUTES)),
                ),
            )
        return token

    def apply_by_owner(self, opportunity_id: str, approval_token: str) -> dict[str, Any]:
        digest = hashlib.sha256(str(approval_token).encode("utf-8")).hexdigest()
        moment = self._now()
        with self._transaction() as connection:
            token = connection.execute(
                "SELECT * FROM approvals WHERE token_hash=? AND opportunity_id=?",
                (digest, str(opportunity_id)),
            ).fetchone()
            if (
                token is None
                or token["used_at"] is not None
                or _moment(datetime.fromisoformat(token["expires_at"])) <= moment
            ):
                raise ApprovalError(
                    "owner approval is invalid, expired, or already used"
                )
            row = connection.execute(
                "SELECT * FROM opportunities WHERE id=?", (str(opportunity_id),)
            ).fetchone()
            if row is None or row["state"] != "ready":
                raise ApprovalError("only a ready opportunity can be applied")
            connection.execute(
                "UPDATE approvals SET used_at=? WHERE token_hash=? AND used_at IS NULL",
                (_stamp(moment), digest),
            )
            return self._record(
                connection, row, "applied", "owner approved", moment
            )

    def begin_apply_journal(
        self,
        opportunity_id: str,
        approval_token: str,
        *,
        project: str | os.PathLike[str],
        owner_ref: str,
        old_commit: str,
        new_commit: str,
        files: list[str],
    ) -> str:
        """Consume the owner's token and journal the filesystem operation atomically."""
        digest = hashlib.sha256(str(approval_token).encode("utf-8")).hexdigest()
        moment = self._now()
        journal_key = uuid.uuid4().hex
        with self._transaction() as connection:
            token = connection.execute(
                "SELECT * FROM approvals WHERE token_hash=? AND opportunity_id=?",
                (digest, str(opportunity_id)),
            ).fetchone()
            if (
                token is None
                or token["used_at"] is not None
                or _moment(datetime.fromisoformat(token["expires_at"])) <= moment
            ):
                raise ApprovalError(
                    "owner approval is invalid, expired, or already used"
                )
            row = connection.execute(
                "SELECT * FROM opportunities WHERE id=?", (str(opportunity_id),)
            ).fetchone()
            if row is None or row["state"] != "ready":
                raise ApprovalError("only a ready opportunity can be applied")
            card = _decode(row["card"], {})
            if not isinstance(card, dict) or not card:
                raise EvidenceError("opportunity has no attached card")
            card.update(
                {
                    "applied_commit": str(new_commit),
                    "owner_ref": str(owner_ref),
                    "applied_parent": str(old_commit),
                }
            )
            encoded = json.dumps(
                card, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
            connection.execute(
                "UPDATE approvals SET used_at=? WHERE token_hash=? AND used_at IS NULL",
                (_stamp(moment), digest),
            )
            connection.execute(
                "UPDATE opportunities SET card=?, updated_at=? WHERE id=?",
                (encoded, _stamp(moment), str(opportunity_id)),
            )
            self._insert_journal(
                connection,
                journal_key,
                opportunity_id,
                project,
                owner_ref,
                old_commit,
                new_commit,
                files,
                "apply",
                None,
            )
        return journal_key

    def begin_undo_journal(
        self,
        opportunity_id: str,
        *,
        project: str | os.PathLike[str],
        owner_ref: str,
        old_commit: str,
        new_commit: str,
        files: list[str],
        aux_ref: str | None,
    ) -> str:
        journal_key = uuid.uuid4().hex
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT state FROM opportunities WHERE id=?", (str(opportunity_id),)
            ).fetchone()
            if row is None or row["state"] != "applied":
                raise TransitionError("only an applied opportunity can be undone")
            self._insert_journal(
                connection,
                journal_key,
                opportunity_id,
                project,
                owner_ref,
                old_commit,
                new_commit,
                files,
                "undo",
                aux_ref,
            )
        return journal_key

    @staticmethod
    def _insert_journal(
        connection: sqlite3.Connection,
        journal_key: str,
        opportunity_id: str,
        project: str | os.PathLike[str],
        owner_ref: str,
        old_commit: str,
        new_commit: str,
        files: list[str],
        kind: str,
        aux_ref: str | None,
    ) -> None:
        connection.execute(
            """INSERT INTO improvement_journal
            (journal_key, id, project, owner_ref, old_commit, new_commit, files,
             kind, owner_token_consumed, process_id, code_running, created_ns,
             aux_ref, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, 'pending')""",
            (
                journal_key,
                str(opportunity_id),
                _canonical_project(project),
                str(owner_ref),
                str(old_commit),
                str(new_commit),
                json.dumps(list(files), ensure_ascii=False),
                kind,
                int(kind == "apply"),
                os.getpid(),
                time.time_ns(),
                aux_ref,
            ),
        )

    def pending_journal(
        self, project: str | os.PathLike[str] | None = None
    ) -> list[dict[str, Any]]:
        connection = self._connect()
        try:
            if project is None:
                rows = connection.execute(
                    "SELECT * FROM improvement_journal WHERE status='pending' "
                    "ORDER BY created_ns, journal_key"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM improvement_journal "
                    "WHERE status='pending' AND project=? "
                    "ORDER BY created_ns, journal_key",
                    (_canonical_project(project),),
                ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["files"] = _decode(item["files"], [])
                result.append(item)
            return result
        except sqlite3.Error as exc:
            raise StoreError(f"cannot read improvement journal: {exc}") from exc
        finally:
            connection.close()

    def finish_journal(self, journal_key: str, *, applied: bool) -> dict[str, Any]:
        moment = self._now()
        with self._transaction() as connection:
            journal = connection.execute(
                "SELECT * FROM improvement_journal WHERE journal_key=?",
                (str(journal_key),),
            ).fetchone()
            if journal is None:
                raise StoreError("improvement journal row is missing")
            if journal["status"] != "pending":
                row = connection.execute(
                    "SELECT * FROM opportunities WHERE id=?", (journal["id"],)
                ).fetchone()
                return self._row(row) or {}
            row = connection.execute(
                "SELECT * FROM opportunities WHERE id=?", (journal["id"],)
            ).fetchone()
            if row is None:
                raise StoreError("journal opportunity is missing")
            if applied:
                if journal["kind"] == "apply" and row["state"] == "ready":
                    result = self._record(
                        connection, row, "applied", "owner approved", moment
                    )
                elif journal["kind"] == "undo" and row["state"] == "applied":
                    result = self._record(
                        connection,
                        row,
                        "undone",
                        "owner restored the tested base"
                        if journal["new_commit"]
                        == _decode(row["card"], {}).get("applied_parent")
                        else "owner created a guarded revert commit",
                        moment,
                    )
                else:
                    raise TransitionError(
                        f"cannot finish {journal['kind']} journal "
                        f"from state {row['state']!r}"
                    )
            else:
                result = self._row(row) or {}
            connection.execute(
                "UPDATE improvement_journal SET status=? WHERE journal_key=?",
                ("completed" if applied else "rolled_back", str(journal_key)),
            )
            return result

    def claim(
        self,
        worker: str,
        project_limit: int,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        owner = str(worker or "").strip()
        if not owner:
            raise ValueError("worker must not be empty")
        limit = max(0, int(project_limit))
        moment = self._now(now)
        timestamp = _stamp(moment)
        with self._transaction() as connection:
            connection.execute(
                "UPDATE opportunities SET lease_owner=NULL, lease_until=NULL "
                "WHERE lease_until IS NOT NULL AND lease_until<=?",
                (timestamp,),
            )
            candidates = connection.execute(
                "SELECT * FROM opportunities WHERE state IN ('seen','researched','planned','tested') "
                "AND (lease_until IS NULL OR lease_until<=?) "
                "ORDER BY project, score DESC, created_at, id",
                (timestamp,),
            ).fetchall()
            projects: dict[str, list[sqlite3.Row]] = {}
            for row in candidates:
                projects.setdefault(str(row["project"]), []).append(row)
            eligible: list[tuple[float, float, str, list[sqlite3.Row]]] = []
            for project, rows in projects.items():
                active = connection.execute(
                    "SELECT COUNT(*) FROM opportunities WHERE project=? AND lease_until>?",
                    (project, timestamp),
                ).fetchone()[0]
                if limit and active >= limit:
                    continue
                attention = connection.execute(
                    "SELECT last_at, weight FROM project_attention WHERE project=?",
                    (project,),
                ).fetchone()
                if attention is None:
                    elapsed = float("inf")
                    weight = max(float(rows[0]["weight"]), 0.001)
                else:
                    last = _moment(datetime.fromisoformat(attention["last_at"]))
                    elapsed = max(0.0, (moment - last).total_seconds())
                    weight = max(float(attention["weight"]), 0.001)
                eligible.append((elapsed * weight, weight, project, rows))
            if not eligible:
                return None
            _, _, chosen_project, rows = max(
                eligible, key=lambda item: (item[0], item[1], item[2])
            )
            chosen = rows[0]
            until = _stamp(moment + timedelta(minutes=LEASE_MINUTES))
            connection.execute(
                "UPDATE opportunities SET lease_owner=?, lease_until=? WHERE id=?",
                (owner, until, chosen["id"]),
            )
            connection.execute(
                "INSERT INTO project_attention (project, last_at, weight) VALUES (?, ?, ?) "
                "ON CONFLICT(project) DO UPDATE SET last_at=excluded.last_at, weight=excluded.weight",
                (chosen_project, timestamp, float(chosen["weight"])),
            )
            claimed = connection.execute(
                "SELECT * FROM opportunities WHERE id=?", (chosen["id"],)
            ).fetchone()
            return self._row(claimed)

    def expire(self, now: datetime | None = None) -> int:
        moment = self._now(now)
        cutoff = _stamp(moment - timedelta(days=READY_DAYS))
        changed = 0
        with self._transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM opportunities WHERE state='ready' AND ready_at<=?",
                (cutoff,),
            ).fetchall()
            for row in rows:
                self._record(
                    connection, row, "planned", "ready card expired after 30 days", moment
                )
                changed += 1
        return changed

    def stats(self) -> dict[str, Any]:
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT project, kind, state, COUNT(*) AS count FROM opportunities "
                "GROUP BY project, kind, state ORDER BY project, kind, state"
            ).fetchall()
        except sqlite3.Error as exc:
            raise StoreError(f"cannot read opportunity statistics: {exc}") from exc
        finally:
            connection.close()
        projects: dict[str, dict[str, Any]] = {}
        kinds: dict[str, dict[str, Any]] = {}
        for row in rows:
            project = projects.setdefault(
                str(row["project"]), {"counts": {}, "acceptance_rate": 0.0}
            )
            kind = kinds.setdefault(str(row["kind"]), {"counts": {}, "acceptance_rate": 0.0})
            state = str(row["state"])
            count = int(row["count"])
            project["counts"][state] = project["counts"].get(state, 0) + count
            kind["counts"][state] = kind["counts"].get(state, 0) + count
        for collection in (projects.values(), kinds.values()):
            for report in collection:
                counts = report["counts"]
                outcomes = counts.get("applied", 0) + counts.get("declined", 0)
                report["acceptance_rate"] = (
                    counts.get("applied", 0) / outcomes if outcomes else 0.0
                )
        return {"projects": projects, "kinds": kinds}

    def prune(self) -> dict[str, int]:
        with self._transaction() as connection:
            rows = connection.execute("SELECT id, history FROM opportunities").fetchall()
            history_trimmed = 0
            for row in rows:
                history = _decode(row["history"], [])
                if len(history) > HISTORY_LIMIT:
                    history_trimmed += len(history) - HISTORY_LIMIT
                    connection.execute(
                        "UPDATE opportunities SET history=? WHERE id=?",
                        (
                            json.dumps(history[-HISTORY_LIMIT:], sort_keys=True),
                            row["id"],
                        ),
                    )
            # "never" and "blocked" are the owner's word, and a quiet refusal is still in force:
            # forgetting one would bring it straight back.
            quiet = _stamp(self._now() - timedelta(days=DECLINED_DAYS))
            closed = connection.execute(
                "SELECT id FROM opportunities WHERE state='applied' "
                "OR (state='declined' AND updated_at<=?) ORDER BY updated_at DESC, id DESC",
                (quiet,),
            ).fetchall()
            connection.execute(
                "DELETE FROM approvals WHERE expires_at<=?",
                (_stamp(self._now() - timedelta(days=1)),),
            )
            excess = [row["id"] for row in closed[CLOSED_LIMIT:]]
            if excess:
                connection.executemany(
                    "DELETE FROM opportunities WHERE id=?", ((item,) for item in excess)
                )
        return {"history_entries_trimmed": history_trimmed, "rows_deleted": len(excess)}

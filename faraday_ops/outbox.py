"""Owner-approved, process-safe drafts for outbound mail."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import sqlite3
import unicodedata
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from . import paths

SCHEMA_VERSION = 1
SEND_LIMIT = timedelta(minutes=10)
SEND_FIELDS = (
    "account",
    "from_address",
    "to",
    "cc",
    "bcc",
    "subject",
    "body",
    "in_reply_to",
    "references",
)
RECIPIENT_FIELDS = ("to", "cc", "bcc")
EDITABLE_FIELDS = frozenset(SEND_FIELDS)
_LOCAL = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*\Z")
_DOMAIN_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
_BIDI = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)
_ZERO_WIDTH = frozenset(
    "\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b\u200c\u200d\u2060"
    "\u3164\ufeff\uffa0"
)


class OutboxError(RuntimeError):
    """The outbox could not safely read or update a mail draft."""


class DigestMismatch(ValueError):
    """The owner approved a different version of a draft."""


@dataclass(frozen=True)
class Draft:
    id: str
    account: str
    from_address: str
    to: tuple[str, ...]
    cc: tuple[str, ...]
    bcc: tuple[str, ...]
    subject: str
    body: str
    in_reply_to: str
    references: str
    source: str
    run_id: str
    private: bool
    state: str
    created_at: str
    updated_at: str
    sent_at: str
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SendResult:
    ok: bool
    message_id: str = ""
    certain: bool = True
    message: str = ""


class Transport(Protocol):
    name: str
    can_send: bool
    can_draft: bool

    def send(self, draft: Draft) -> SendResult: ...

    def save_draft(self, draft: Draft) -> SendResult: ...


def _stamp(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _header(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{name} must not contain a line break")
    for char in value:
        if (
            unicodedata.category(char) in {"Cc", "Cf", "Cs"}
            or char in _BIDI
            or char in _ZERO_WIDTH
        ):
            raise ValueError(f"{name} contains a control or directional character")
    return value


def _address(value: Any) -> str:
    address = _header(value, "address").strip()
    if not address or address.count("@") != 1 or any(char in address for char in '<>,";:()[]\\'):
        raise ValueError("recipient must be one plain email address")
    local, domain = address.rsplit("@", 1)
    if len(local.encode("utf-8")) > 64 or not _LOCAL.fullmatch(local):
        raise ValueError("recipient must be one plain email address")
    if not domain or domain.endswith(".") or len(domain) > 253:
        raise ValueError("recipient must have a valid domain")
    try:
        ascii_domain = domain.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("recipient must have a valid domain") from exc
    # Some letters are folded into others on the way ("faß" becomes "fass"), which is another
    # domain: mail must go where the owner sees it going.
    for shown, sent in zip(domain.split("."), ascii_domain.split("."), strict=False):
        if not shown.isascii() and (
            not sent.startswith("xn--")
            or sent.encode("ascii").decode("idna") != unicodedata.normalize("NFC", shown).lower()
        ):
            raise ValueError("recipient domain is not written the way it is delivered")
    labels = ascii_domain.split(".")
    if len(local.encode("ascii")) + 1 + len(ascii_domain) > 254:
        raise ValueError("recipient must be a valid email address")
    if len(ascii_domain) > 253 or len(labels) < 2 or any(
        len(label) > 63 or not _DOMAIN_LABEL.fullmatch(label) for label in labels
    ):
        raise ValueError("recipient must have a valid domain")
    return f"{local}@{domain}"


def ascii_address(address: str) -> str:
    """The address as it is delivered."""
    local, domain = address.rsplit("@", 1)
    return f"{local}@{domain.encode('idna').decode('ascii')}"


def _recipients(values: Any) -> tuple[str, ...]:
    if isinstance(values, str):
        values = (values,)
    if not isinstance(values, (tuple, list)):
        raise ValueError("recipients must be a list of plain addresses")
    return tuple(_address(item) for item in values)


def _display_address(address: str) -> str:
    _, domain = address.rsplit("@", 1)
    try:
        ascii_domain = domain.encode("idna").decode("ascii")
    except UnicodeError:
        return address
    return address if ascii_domain.casefold() == domain.casefold() else f"{address} ({ascii_domain})"


def _process_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _normalize(values: dict[str, Any]) -> dict[str, Any]:
    account = _header(values.get("account"), "account").strip()
    if not account or len(account) > 200:
        raise ValueError("account is required")
    from_address = _address(values.get("from_address"))
    recipients = {
        field: list(_recipients(values.get(field, ()))) for field in RECIPIENT_FIELDS
    }
    seen: set[str] = set()
    # Keep the first occurrence, preferring To, then Cc, then Bcc.
    for field in RECIPIENT_FIELDS:
        unique = []
        for address in recipients[field]:
            key = address.casefold()
            if key not in seen:
                seen.add(key)
                unique.append(address)
        recipients[field] = unique
    if not any(recipients.values()):
        raise ValueError("draft must have 1 to 20 recipients")
    if sum(map(len, recipients.values())) > 20:
        raise ValueError("draft must have 1 to 20 recipients")

    subject = _header(values.get("subject", ""), "subject")
    if len(subject) > 300:
        raise ValueError("subject must be at most 300 characters")
    body = values.get("body", "")
    if not isinstance(body, str) or len(body) > 100_000:
        raise ValueError("body must be text of at most 100000 characters")
    if any(
        unicodedata.category(char) in {"Cc", "Cs"} and char not in "\n\t"
        for char in body
    ):
        raise ValueError("body contains a control character")
    if any(char in "\u202d\u202e" for char in body):
        raise ValueError("body contains a character that reverses how text is shown")
    source = values.get("source", "owner")
    if source not in {"model", "owner"}:
        raise ValueError("source must be model or owner")
    run_id = values.get("run_id", "")
    private = values.get("private", False)
    if not isinstance(run_id, str) or not isinstance(private, bool):
        raise ValueError("run_id must be text and private must be boolean")
    return {
        "account": account,
        "from_address": from_address,
        **{field: tuple(recipients[field]) for field in RECIPIENT_FIELDS},
        "subject": subject,
        "body": body,
        "in_reply_to": _header(values.get("in_reply_to", ""), "in_reply_to")[:500],
        "references": _header(values.get("references", ""), "references")[:4000],
        "source": source,
        "run_id": run_id,
        "private": private,
    }


class Outbox:
    """SQLite outbox. Claiming a send is serialized across processes."""

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        clock: Any = None,
    ) -> None:
        self.path = Path(path).expanduser() if path else paths.home() / "outbox.db"
        self.clock = clock or (lambda: datetime.now(UTC))
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Private before SQLite opens it, so its side files are private too.
        with contextlib.suppress(FileExistsError):
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        self._initialize()
        self.prune()

    def _now(self) -> str:
        return _stamp(self.clock())

    def _connect(self) -> sqlite3.Connection:
        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(
                self.path, timeout=10, isolation_level=None, check_same_thread=False
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout=10000")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA foreign_keys=ON")
        except sqlite3.Error as exc:
            if connection is not None:
                connection.close()
            raise OutboxError(f"cannot open outbox database {self.path}: {exc}") from exc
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

    @contextlib.contextmanager
    def _reader(self):
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        try:
            with self._transaction() as connection:
                version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                if version > SCHEMA_VERSION:
                    raise OutboxError(f"unknown outbox schema version {version}")
                if version == 0:
                    statements = (
                        """CREATE TABLE drafts (
                            id TEXT PRIMARY KEY, account TEXT NOT NULL, from_address TEXT NOT NULL,
                            to_json TEXT NOT NULL, cc_json TEXT NOT NULL, bcc_json TEXT NOT NULL,
                            subject TEXT NOT NULL, body TEXT NOT NULL, in_reply_to TEXT NOT NULL,
                            references_value TEXT NOT NULL, source TEXT NOT NULL, run_id TEXT NOT NULL,
                            private INTEGER NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL,
                            updated_at TEXT NOT NULL, sent_at TEXT NOT NULL DEFAULT '',
                            detail TEXT NOT NULL DEFAULT '', sending_pid INTEGER
                        )""",
                        "CREATE INDEX drafts_state ON drafts(state, updated_at)",
                        """CREATE TABLE audit (
                            sequence INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
                            id TEXT NOT NULL, account TEXT NOT NULL, recipients_count INTEGER NOT NULL,
                            result TEXT NOT NULL
                        )""",
                        """CREATE TABLE sent_recipients (
                            address_key TEXT PRIMARY KEY
                        )""",
                        """CREATE TABLE accounts (
                            id TEXT PRIMARY KEY, config_json TEXT NOT NULL,
                            can_send INTEGER NOT NULL DEFAULT 0,
                            can_draft INTEGER NOT NULL DEFAULT 0
                        )""",
                    )
                    for statement in statements:
                        connection.execute(statement)
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                rows = connection.execute(
                    "SELECT id, account, to_json, cc_json, bcc_json, sending_pid, updated_at "
                    "FROM drafts WHERE state='sending'"
                ).fetchall()
                for row in rows:
                    # A number can be reused: no send takes this long.
                    recent = row["updated_at"] > _stamp(self.clock() - SEND_LIMIT)
                    if recent and _process_alive(row["sending_pid"]):
                        continue
                    count = sum(
                        len(json.loads(row[f"{field}_json"]))
                        for field in RECIPIENT_FIELDS
                    )
                    connection.execute(
                        "UPDATE drafts SET state='unknown', detail=?, updated_at=?,sending_pid=NULL "
                        "WHERE id=?",
                        ("process ended while sending; check the Sent folder", self._now(), row["id"]),
                    )
                    self._audit(connection, row["id"], row["account"], count, "unknown")
        except sqlite3.Error as exc:
            raise OutboxError(f"cannot initialize outbox database {self.path}: {exc}") from exc

    @staticmethod
    def _row(row: sqlite3.Row | None) -> Draft | None:
        if row is None:
            return None
        return Draft(
            id=row["id"],
            account=row["account"],
            from_address=row["from_address"],
            to=tuple(json.loads(row["to_json"])),
            cc=tuple(json.loads(row["cc_json"])),
            bcc=tuple(json.loads(row["bcc_json"])),
            subject=row["subject"],
            body=row["body"],
            in_reply_to=row["in_reply_to"],
            references=row["references_value"],
            source=row["source"],
            run_id=row["run_id"],
            private=bool(row["private"]),
            state=row["state"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            sent_at=row["sent_at"],
            detail=row["detail"],
        )

    @staticmethod
    def _values(values: dict[str, Any]) -> tuple[Any, ...]:
        return (
            values["account"],
            values["from_address"],
            json.dumps(values["to"], ensure_ascii=False),
            json.dumps(values["cc"], ensure_ascii=False),
            json.dumps(values["bcc"], ensure_ascii=False),
            values["subject"],
            values["body"],
            values["in_reply_to"],
            values["references"],
            values["source"],
            values["run_id"],
            int(values["private"]),
        )

    def _audit(
        self, connection: sqlite3.Connection, draft_id: str, account: str, count: int, result: str
    ) -> None:
        connection.execute(
            "INSERT INTO audit(at,id,account,recipients_count,result) VALUES(?,?,?,?,?)",
            (self._now(), draft_id, account, count, result[:120]),
        )

    def create(self, **fields: Any) -> Draft:
        values = _normalize(fields)
        now = self._now()
        draft_id = uuid.uuid4().hex
        with self._transaction() as connection:
            if values["source"] == "model" and values["run_id"]:
                count = connection.execute(
                    "SELECT COUNT(*) FROM drafts WHERE source='model' AND run_id=?",
                    (values["run_id"],),
                ).fetchone()[0]
                if count >= 5:
                    raise ValueError("a run can create at most 5 drafts")
            connection.execute(
                """INSERT INTO drafts(
                    id,account,from_address,to_json,cc_json,bcc_json,subject,body,
                    in_reply_to,references_value,source,run_id,private,state,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'draft',?,?)""",
                (draft_id, *self._values(values), now, now),
            )
            self._audit(connection, draft_id, values["account"], sum(map(len, (values["to"], values["cc"], values["bcc"]))), "created")
        return self.get(draft_id)  # type: ignore[return-value]

    def get(self, draft_id: str) -> Draft | None:
        with self._reader() as connection:
            row = connection.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
        return self._row(row)

    def list(self, *, states: tuple[str, ...] | None = None) -> list[Draft]:
        with self._reader() as connection:
            if states:
                placeholders = ",".join("?" for _ in states)
                rows = connection.execute(
                    f"SELECT * FROM drafts WHERE state IN ({placeholders}) ORDER BY created_at,id",
                    states,
                ).fetchall()
            else:
                rows = connection.execute("SELECT * FROM drafts ORDER BY created_at,id").fetchall()
        return [self._row(row) for row in rows if row is not None]

    @staticmethod
    def digest(draft: Draft) -> str:
        payload = {field: getattr(draft, field) for field in SEND_FIELDS}
        payload = {key: list(value) if isinstance(value, tuple) else value for key, value in payload.items()}
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @staticmethod
    def digest_matches(draft: Draft, value: str) -> bool:
        return (
            isinstance(value, str)
            and bool(re.fullmatch(r"[0-9a-f]{64}", value))
            and secrets.compare_digest(Outbox.digest(draft), value)
        )

    @staticmethod
    def display_address(address: str) -> str:
        return _display_address(address)

    def edit(
        self, draft_id: str, changes: dict[str, Any], *, expected_digest: str | None = None
    ) -> Draft:
        if not isinstance(changes, dict) or set(changes) - EDITABLE_FIELDS:
            raise ValueError("edit contains unsupported fields")
        current = self.get(draft_id)
        if current is None:
            raise ValueError("unknown draft")
        merged = {field: getattr(current, field) for field in SEND_FIELDS}
        merged.update(changes)
        merged.update(source=current.source, run_id=current.run_id, private=current.private)
        values = _normalize(merged)
        with self._transaction() as connection:
            row = connection.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
            if row is None or row["state"] != "draft":
                raise ValueError("only a draft can be edited")
            current_draft = self._row(row)
            if expected_digest is not None and (
                current_draft is None
                or not self.digest_matches(current_draft, expected_digest)
            ):
                raise DigestMismatch("draft digest does not match the displayed draft")
            connection.execute(
                """UPDATE drafts SET account=?,from_address=?,to_json=?,cc_json=?,bcc_json=?,
                   subject=?,body=?,in_reply_to=?,references_value=?,updated_at=? WHERE id=?""",
                (*self._values(values)[:9], self._now(), draft_id),
            )
            self._audit(
                connection, draft_id, values["account"],
                sum(map(len, (values["to"], values["cc"], values["bcc"]))), "edited"
            )
        return self.get(draft_id)  # type: ignore[return-value]

    def new_recipients(self, draft: Draft) -> tuple[str, ...]:
        addresses = tuple(address for field in RECIPIENT_FIELDS for address in getattr(draft, field))
        with self._reader() as connection:
            rows = connection.execute("SELECT address_key FROM sent_recipients").fetchall()
        known = {row["address_key"] for row in rows}
        return tuple(address for address in addresses if address.casefold() not in known)

    def send(
        self,
        draft_id: str,
        digest: str,
        transport: Transport,
        *,
        explicit_sensitive_ok: bool = False,
        cfg: dict[str, Any] | None = None,
    ) -> Draft:
        with self._transaction() as connection:
            row = connection.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
            draft = self._row(row)
            if draft is None:
                raise ValueError("unknown draft")
            if not self.digest_matches(draft, digest):
                raise DigestMismatch("draft digest does not match the displayed draft")
            if draft.state != "draft":
                return draft
            if not getattr(transport, "can_send", False):
                raise ValueError("this account is not permitted to send")

            # Outbound content guard — block before any state change or transport call.
            from .safety.outbound_guard import enforce_outbound_guard

            enforce_outbound_guard(
                f"{draft.subject}\n{draft.body}",
                channel="outbox",
                explicit_sensitive_ok=explicit_sensitive_ok,
                cfg=cfg,
            )

            connection.execute(
                "UPDATE drafts SET state='sending',updated_at=?,sending_pid=? "
                "WHERE id=? AND state='draft'",
                (self._now(), os.getpid(), draft_id),
            )
            claimed = self._row(
                connection.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
            )
            if claimed is None or claimed.state != "sending":
                raise OutboxError("could not claim draft for sending")

        try:
            result = transport.send(claimed)
            if not isinstance(result, SendResult):
                raise TypeError("transport returned an invalid send result")
        except Exception as exc:  # noqa: BLE001 - any transport exception makes acceptance uncertain
            return self._finish_send(
                claimed, "unknown", f"{type(exc).__name__}: {exc}", "", ()
            )

        if result.ok:
            recipients = tuple(
                address for field in RECIPIENT_FIELDS for address in getattr(claimed, field)
            )
            return self._finish_send(
                claimed, "sent", result.message, result.message_id, recipients
            )
        state = "failed" if result.certain else "unknown"
        return self._finish_send(claimed, state, result.message, "", ())

    def _finish_send(
        self, draft: Draft, state: str, detail: str, message_id: str, recipients: tuple[str, ...]
    ) -> Draft:
        with self._transaction() as connection:
            current = connection.execute(
                "SELECT * FROM drafts WHERE id=?", (draft.id,)
            ).fetchone()
            if current is None or current["state"] != "sending":
                return self._row(current) or draft
            now = self._now()
            visible_detail = (message_id or detail or "")[:500]
            connection.execute(
                "UPDATE drafts SET state=?,detail=?,sent_at=?,updated_at=?,sending_pid=NULL "
                "WHERE id=?",
                (state, visible_detail, now if state == "sent" else "", now, draft.id),
            )
            if state == "sent":
                connection.executemany(
                    "INSERT OR IGNORE INTO sent_recipients(address_key) VALUES(?)",
                    [(address.casefold(),) for address in recipients],
                )
            self._audit(connection, draft.id, draft.account, sum(map(len, (draft.to, draft.cc, draft.bcc))), state)
        return self.get(draft.id)  # type: ignore[return-value]

    def delete(self, draft_id: str) -> Draft:
        with self._transaction() as connection:
            row = connection.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
            draft = self._row(row)
            if draft is None:
                raise ValueError("unknown draft")
            if draft.state == "sending":
                raise ValueError("a draft being sent cannot be deleted")
            connection.execute(
                "UPDATE drafts SET state='deleted',updated_at=? WHERE id=?",
                (self._now(), draft_id),
            )
            self._audit(connection, draft_id, draft.account, sum(map(len, (draft.to, draft.cc, draft.bcc))), "deleted")
        return self.get(draft_id)  # type: ignore[return-value]

    def reopen(self, draft_id: str) -> Draft:
        with self._transaction() as connection:
            row = connection.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
            draft = self._row(row)
            if draft is None:
                raise ValueError("unknown draft")
            if draft.state != "failed":
                raise ValueError("only a certain failure can be reopened")
            connection.execute(
                "UPDATE drafts SET state='draft',detail='',updated_at=? WHERE id=?",
                (self._now(), draft_id),
            )
            self._audit(connection, draft_id, draft.account, sum(map(len, (draft.to, draft.cc, draft.bcc))), "reopened")
        return self.get(draft_id)  # type: ignore[return-value]

    def prune(self) -> int:
        cutoff = _stamp(self.clock() - timedelta(days=30))
        with self._transaction() as connection:
            cursor = connection.execute(
                "UPDATE drafts SET body='' WHERE state IN ('sent','deleted') "
                "AND updated_at < ? AND body != ''",
                (cutoff,),
            )
            return cursor.rowcount

    def audit(self) -> list[dict[str, Any]]:
        with self._reader() as connection:
            rows = connection.execute(
                "SELECT at,id,account,recipients_count,result FROM audit ORDER BY sequence"
            ).fetchall()
        return [dict(row) for row in rows]

    def add_smtp_account(
        self, account: str, config: dict[str, Any], *, can_send: bool = False
    ) -> None:
        if (
            not isinstance(account, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", account)
            or account in {".", ".."}
        ):
            raise ValueError("account ID must use letters, numbers, dot, underscore or dash")
        host = config.get("host")
        port = config.get("port")
        from_address = _address(config.get("from_address"))
        username = _header(config.get("username", from_address), "username")
        if not isinstance(host, str) or not host.strip() or port not in {465, 587}:
            raise ValueError("SMTP requires a host and TLS port 465 or 587")
        host = _header(host, "SMTP host").strip()
        if not host:
            raise ValueError("SMTP host is required")
        stored = {
            "host": host.strip(),
            "port": port,
            "username": username,
            "from_address": from_address,
            "allow_local": bool(config.get("allow_local", False)),
        }
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO accounts(id,config_json,can_send,can_draft) VALUES(?,?,?,0) "
                "ON CONFLICT(id) DO UPDATE SET config_json=excluded.config_json,can_send=excluded.can_send",
                (account.strip(), json.dumps(stored), int(can_send)),
            )

    def remove_account(self, account: str) -> bool:
        with self._transaction() as connection:
            cursor = connection.execute("DELETE FROM accounts WHERE id=?", (account,))
            return cursor.rowcount > 0

    def account_configs(self) -> dict[str, tuple[dict[str, Any], bool, bool]]:
        with self._reader() as connection:
            rows = connection.execute(
                "SELECT id,config_json,can_send,can_draft FROM accounts ORDER BY id"
            ).fetchall()
        return {
            row["id"]: (json.loads(row["config_json"]), bool(row["can_send"]), bool(row["can_draft"]))
            for row in rows
        }


def digest(draft: Draft) -> str:
    return Outbox.digest(draft)


def transports(store: Outbox | None = None) -> dict[str, Transport]:
    from .outbox_smtp import SMTPTransport
    from . import outbox_grants
    from .accounts import store as account_store

    outbox = store or Outbox()
    result: dict[str, Transport] = {}
    for account, (config, can_send, can_draft) in outbox.account_configs().items():
        result[account] = SMTPTransport(
            account,
            config,
            secret_path=paths.home() / "outbox" / account / "secret.json",
            can_send=can_send,
            can_draft=can_draft,
            allow_local=config.get("allow_local", False),
        )
    for account in account_store.list_accounts():
        if account["provider"] not in {"google", "microsoft"}:
            continue
        account_id = account["id"]
        permissions = {}
        for permission in ("read_one", "save_draft", "send"):
            grant = outbox_grants.get_grant(account_id, permission)
            if grant is not None:
                permissions[permission] = grant
        if account_id in result:
            raise ValueError("two mail accounts use the same ID")
        if account["provider"] == "google":
            from .outbox_google import GoogleTransport

            result[account_id] = GoogleTransport(account_id, permissions, outbox=outbox)
        else:
            from .outbox_microsoft import MicrosoftTransport

            result[account_id] = MicrosoftTransport(account_id, permissions)
    return result

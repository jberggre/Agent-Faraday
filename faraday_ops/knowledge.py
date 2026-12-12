"""The single-file knowledge base: rules, memories, keyword search, vectors.

`knowledge.db` is one file with three writers, and each owns its own tables:

* `mcp_servers/verifier_gate.py` owns `verification_logs`. It migrates that table
  itself and is the only module that writes it.
* this module owns `system_rules` (with its FTS5 and vector indexes),
  `memory_docs` / `memory_fts` / `memory_vec`, and the `entities` / `links` graph.
* SQLite owns the WAL; `checkpoint()` is the supported way to truncate it
  (`cron/daily_refresh.sh`).

Two properties are load-bearing, and both are the same fail-closed rule the rest
of the repo follows:

1. **FTS5 is the floor.** It ships with CPython's SQLite, so keyword retrieval
   works on a node where nothing extra was installed. Vector search is optional
   and always *reported*: when `sqlite-vec` is absent, `vector_enabled` is False
   and `similar_rules()` refuses instead of returning an unranked list dressed up
   as a similarity result.
2. **The dimension is part of the schema.** `storage.embedding_dimension` in
   `config/config.yaml` is the contract (build spec check 2). Swapping in a model
   with a different dimension is a refusal, never a silent re-embed
   (`skills/embedder/memory-index.md`).

The build spec's own schema (section 5) is followed with three corrections that
SQLite requires and the spec omitted:

* FTS5 external-content tables need triggers, otherwise the index silently goes
  stale after every insert.
* `vec0` cannot be created on a node without the extension loaded, so it is
  created only when the extension is.
* The index dimension is recorded in `schema_meta`, so a corrected config is
 detected instead of corrupting an existing index.

The graph is deliberately not a note-taking app's backlink graph. `entities` is a
registry of stable ids (`product:widget`, `decision:d-012`, `rule:R-3`) and
`links` is `(from_id, relation, to_id)` with real foreign keys and a no-self-link
check. It is what makes "which product did this rule cost us" a join instead of a
paragraph: orders and the ledger live in `faraday.db`, so the links are soft
references by id - named, checked, and joined by hand - not cross-database FKs
SQLite cannot enforce.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import struct
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from . import plugin_api
from .persona_names import canonical_persona, stored_names

DEFAULT_DIMENSION = 768
SYSTEM_DB = Path("/var/lib/faraday/knowledge.db")
DEVELOPMENT_DB = Path(__file__).resolve().parent.parent / "data" / "knowledge.db"
SCHEMA_VERSION = 6
PERSONAS = ("nebula", "sparky")

# The nouns Faraday actually needs to join: money, work and decisions. A new kind
# is a deliberate change here, not a free-form string an agent invents.
ENTITY_KINDS = (
    "product",
    "customer",
    "invoice",
    "decision",
    "rule",
    "incident",
    "experiment",
)
# `product:widget`, `decision:d-012`, `rule:R-3`. The kind prefix is part of the
# id, so a bare integer can never be ambiguous in a link or a log line.
ENTITY_ID_RE = re.compile(r"^([a-z][a-z0-9_]{1,23}):([A-Za-z0-9][A-Za-z0-9._:-]{0,119})$")
RELATION_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
ENTITY_KIND_KEY = "entity_kinds"

# Extension points an optional pack fills in `_load_pack` below.
SCHEMA_EXTRA = ""  # more CREATE statements, run after the core schema
EXTRA_COUNTS: dict[str, str] = {}  # stats key -> table, reported after `links`
EXAMPLE_ENTITY = "product:widget"
EXAMPLE_RELATION = "decision:d-012 supersedes decision:d-009"
EXAMPLE_MERGE = "product:widget product:widgets"
EXAMPLE_IDS = ("product:widget", "decision:d-012", "rule:R-3")


def register_entity_kind(kind: str, *, after: str | None = None) -> None:
    """Add an entity kind (a pack's noun), after `after` when that kind exists."""
    _ensure_shop()
    global ENTITY_KINDS
    if kind in ENTITY_KINDS:
        return
    kinds = list(ENTITY_KINDS)
    kinds.insert(kinds.index(after) + 1 if after in kinds else len(kinds), kind)
    ENTITY_KINDS = tuple(kinds)

# A model may only write a rule into a category that exists here. An invented
# category ("general advice") is how a rule base turns into a pile of opinions.
RULE_CATEGORIES = (
    "python_style",
    "bash_style",
    "powershell_style",
    "hardware_limit",
    "routing",
    "operations",
)


def rule_categories() -> tuple[str, ...]:
    """Core categories plus any plugin-registered ones, read at call time."""
    _ensure_shop()
    from . import plugin_api as _pa
    core = RULE_CATEGORIES
    try:
        registry = _pa.active()
        extra = tuple(name for name in registry.rule_categories if name not in core)
        return core + extra
    except Exception:  # noqa: BLE001 - a broken registry must not break core categories
        return core


DIMENSION_KEY = "embedding_dimension"


class KnowledgeError(RuntimeError):
    """The database is missing, the query is unusable, or an index disagrees."""


# --------------------------------------------------------------------------
# Paths and configuration
# --------------------------------------------------------------------------
def resolve_db_path(override: str | os.PathLike[str] | None = None) -> Path:
    """FARADAY_DB wins; then the hub's system path; then a repo-local dev file.

    Same precedence as `mcp_servers/verifier_gate.py`, deliberately: both modules
    write to the same file, so they must agree which file that is.
    """
    _ensure_shop()
    if override:
        return Path(override).expanduser()
    env = os.environ.get("FARADAY_DB")
    if env:
        return Path(env).expanduser()
    if os.name != "nt" and SYSTEM_DB.parent.is_dir():
        return SYSTEM_DB
    return DEVELOPMENT_DB


def _configured_sqlite_path() -> str | None:
    try:
        from . import config as config_mod

        value = config_mod.get(config_mod.load(), "storage", "sqlite_path")
    except Exception:  # noqa: BLE001 - config is optional for a bare index
        return None
    return str(value) if value else None


def database_path() -> Path:
    """One answer for every caller: FARADAY_DB, then the hub path, then dev.

    The configured `/var/lib/faraday/knowledge.db` is used only when its directory
    exists. Passing it unconditionally is how a workstation run as a normal user
    ends in `PermissionError: /var/lib/faraday`, which is what the first smoke test
    of `memory --init` did.
    """
    _ensure_shop()
    env = os.environ.get("FARADAY_DB")
    if env:
        return Path(env).expanduser()
    configured = _configured_sqlite_path()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.exists() or candidate.parent.is_dir():
            return candidate
    return resolve_db_path()


def configured_dimension() -> int:
    """The index dimension: env override, then config, then the 768 default."""
    _ensure_shop()
    env = os.environ.get("FARADAY_EMBED_DIM")
    if env:
        try:
            return int(env)
        except ValueError as exc:
            raise KnowledgeError(f"FARADAY_EMBED_DIM is not an integer: {env!r}") from exc
    try:
        from . import config as config_mod

        value = config_mod.get(
            config_mod.load(), "storage", "embedding_dimension", default=DEFAULT_DIMENSION
        )
        return int(value or DEFAULT_DIMENSION)
    except Exception:  # noqa: BLE001 - config is optional for a bare index
        return DEFAULT_DIMENSION


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _fts_query(text: str) -> str:
    """Turn user text into an FTS5 OR-query of quoted tokens.

    Passing raw input to MATCH lets a stray quote or `NEAR(` become a syntax
    error, so tokens are extracted and each one quoted.
    """
    tokens = re.findall(r"\w+", text or "")
    if not tokens:
        raise KnowledgeError("search query contains no searchable words")
    return " OR ".join(f'"{token}"' for token in tokens[:16])


def _vector_bytes(embedding: Sequence[float]) -> bytes:
    """float32 little-endian blob, the layout vec0 stores."""
    values = [float(value) for value in embedding]
    return struct.pack(f"<{len(values)}f", *values)


def entity_id(kind: str, local_id: str | int) -> str:
    """Build a stable id: `entity_id("decision", "d-012")` -> `decision:d-012`."""
    kind = (kind or "").strip().lower()
    if kind not in ENTITY_KINDS:
        raise KnowledgeError(
            f"unknown entity kind {kind!r}; allowed: {', '.join(ENTITY_KINDS)}"
        )
    local = str(local_id).strip()
    if not local:
        raise KnowledgeError(f"a {kind} entity needs a local id")
    value = f"{kind}:{local}"
    _parse_entity_id(value)
    return value


def _parse_entity_id(value: str) -> tuple[str, str]:
    """(id, kind) for a well-formed id; a refusal otherwise."""
    text = str(value or "").strip()
    match = ENTITY_ID_RE.match(text)
    if not match:
        raise KnowledgeError(
            f"entity id {text!r} must look like kind:local_id (e.g. "
            + ", ".join(EXAMPLE_IDS)
            + ")"
        )
    kind = match.group(1)
    if kind not in ENTITY_KINDS:
        raise KnowledgeError(
            f"unknown entity kind {kind!r}; allowed: {', '.join(ENTITY_KINDS)}"
        )
    return text, kind


def _parse_relation(value: str) -> str:
    relation = (value or "").strip().lower()
    if not RELATION_RE.match(relation):
        raise KnowledgeError(
            f"relation {value!r} must be lower snake_case, e.g. produced_by, part_of, supersedes"
        )
    return relation


def _metadata_dict(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


# --------------------------------------------------------------------------
# The database
# --------------------------------------------------------------------------
class Knowledge:
    """One open connection with the schema guaranteed and vector state known."""

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        dimension: int | None = None,
        load_vector: bool = True,
    ) -> None:
        _ensure_shop()
        self.path = Path(path).expanduser() if path else database_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.dimension = int(dimension or configured_dimension())
        if self.dimension <= 0:
            raise KnowledgeError(f"embedding dimension must be positive, got {self.dimension}")
        self.conn = sqlite3.connect(self.path)
        # The knowledge base holds business state and verification history; it
        # is node-local and must not be readable by another local account.
        with contextlib.suppress(OSError):
            self.path.chmod(0o600)
        self.conn.row_factory = sqlite3.Row
        # Links must not point at an entity that was never registered, and a
        # deleted entity must not leave dangling edges.
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.vector_enabled = self._load_vector() if load_vector else False
        self._ensure_schema()

    # -- lifecycle ---------------------------------------------------------
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        with contextlib.suppress(sqlite3.Error):
            self.conn.close()

    # -- extension ---------------------------------------------------------
    def _load_vector(self) -> bool:
        """True only if an extension loaded *and* answers `vec_version()`."""
        loader = os.environ.get("FARADAY_SQLITE_VEC")
        with contextlib.suppress(AttributeError, sqlite3.Error):
            self.conn.enable_load_extension(True)
        try:
            if loader:
                self.conn.load_extension(loader)
            else:
                import sqlite_vec  # type: ignore[import-not-found]

                sqlite_vec.load(self.conn)
        except (ImportError, AttributeError, OSError, sqlite3.Error):
            return False
        finally:
            with contextlib.suppress(AttributeError, sqlite3.Error):
                self.conn.enable_load_extension(False)
        try:
            self.conn.execute("SELECT vec_version()").fetchone()
        except sqlite3.Error:
            return False
        return True

    # -- schema ------------------------------------------------------------
    def _ensure_schema(self) -> None:
        conn = self.conn
        conn.executescript(
            """
            PRAGMA journal_mode = WAL;
            PRAGMA synchronous = NORMAL;

            CREATE TABLE IF NOT EXISTS schema_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS system_rules (
                rule_id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                rule_text TEXT NOT NULL,
                created_at TEXT NOT NULL,
                source_reflection_id INTEGER,
                embedded INTEGER NOT NULL DEFAULT 0
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS system_rules_fts USING fts5(
                category,
                rule_text,
                content='system_rules',
                content_rowid='rule_id'
            );

            CREATE TRIGGER IF NOT EXISTS system_rules_ai AFTER INSERT ON system_rules BEGIN
                INSERT INTO system_rules_fts(rowid, category, rule_text)
                VALUES (new.rule_id, new.category, new.rule_text);
            END;

            CREATE TRIGGER IF NOT EXISTS system_rules_ad AFTER DELETE ON system_rules BEGIN
                INSERT INTO system_rules_fts(system_rules_fts, rowid, category, rule_text)
                VALUES ('delete', old.rule_id, old.category, old.rule_text);
            END;

            CREATE TRIGGER IF NOT EXISTS system_rules_au AFTER UPDATE ON system_rules BEGIN
                INSERT INTO system_rules_fts(system_rules_fts, rowid, category, rule_text)
                VALUES ('delete', old.rule_id, old.category, old.rule_text);
                INSERT INTO system_rules_fts(rowid, category, rule_text)
                VALUES (new.rule_id, new.category, new.rule_text);
            END;

            CREATE TABLE IF NOT EXISTS memory_docs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL UNIQUE,
                topic TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                persona_scope TEXT NOT NULL DEFAULT 'nebula',
                created_at TEXT NOT NULL,
                embedded INTEGER NOT NULL DEFAULT 0
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                topic,
                content,
                persona_scope,
                timestamp
            );

            CREATE TABLE IF NOT EXISTS entities (
                entity_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                metadata TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS entities_kind ON entities(kind);

            CREATE TABLE IF NOT EXISTS links (
                from_id TEXT NOT NULL REFERENCES entities(entity_id) ON DELETE CASCADE,
                relation TEXT NOT NULL,
                to_id TEXT NOT NULL REFERENCES entities(entity_id) ON DELETE CASCADE,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                PRIMARY KEY (from_id, relation, to_id),
                CHECK (from_id <> to_id)
            );

            CREATE INDEX IF NOT EXISTS links_to ON links(to_id);

            CREATE TABLE IF NOT EXISTS memory_clean (
                item_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                persona_scope TEXT NOT NULL DEFAULT 'both',
                source_hash TEXT NOT NULL,
                topic TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                cleaned_at TEXT NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS memory_clean_fts USING fts5(topic, content, item_id UNINDEXED);
            """
        )
        if SCHEMA_EXTRA:
            conn.executescript(SCHEMA_EXTRA)

        stored = self._meta(DIMENSION_KEY)
        if stored is None:
            self._set_meta(DIMENSION_KEY, str(self.dimension))
        elif int(stored) != self.dimension:
            raise KnowledgeError(
                f"{self.path} indexes {stored}-dimension vectors but config says "
                f"{self.dimension}. Re-embedding into an existing index is refused: "
                "fix storage.embedding_dimension or start a new database."
            )

        if self.vector_enabled:
            # The dimension comes from int() above, never from caller text.
            conn.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS system_rules_vec USING vec0("
                f"rule_id INTEGER PRIMARY KEY, embedding float[{self.dimension}])"
            )
            conn.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS memory_vec USING vec0("
                f"doc_row INTEGER PRIMARY KEY, embedding float[{self.dimension}])"
            )
        conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")
        conn.commit()

    def _meta(self, key: str) -> str | None:
        try:
            row = self.conn.execute("SELECT value FROM schema_meta WHERE key = ?", (key,)).fetchone()
        except sqlite3.Error:
            return None
        return None if row is None else str(row["value"])

    def _set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO schema_meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    # -- entities and links ------------------------------------------------
    def upsert_entity(
        self,
        entity_id: str,
        *,
        kind: str | None = None,
        label: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Register or refresh one thing. The id decides the kind; `kind` may only agree."""
        eid, parsed = _parse_entity_id(entity_id)
        if kind is not None and (kind or "").strip().lower() != parsed:
            raise KnowledgeError(
                f"entity {eid!r} is a {parsed}; refusing to store it as {kind!r}. "
                "The kind is part of the id."
            )
        text = json.dumps(metadata, sort_keys=True) if metadata is not None else None
        existing = self.conn.execute(
            "SELECT metadata FROM entities WHERE entity_id = ?", (eid,)
        ).fetchone()
        if existing is None:
            self.conn.execute(
                "INSERT INTO entities(entity_id, kind, label, metadata, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (eid, parsed, label, text or "{}", _now()),
            )
            inserted = True
        else:
            self.conn.execute(
                "UPDATE entities SET label = ?, metadata = ? WHERE entity_id = ?",
                (label, text if text is not None else str(existing["metadata"]), eid),
            )
            inserted = False
        self.conn.commit()
        return {"entity_id": eid, "kind": parsed, "inserted": inserted}

    def get_entity(self, entity_id: str) -> dict[str, Any] | None:
        eid, _ = _parse_entity_id(entity_id)
        row = self.conn.execute(
            "SELECT entity_id, kind, label, metadata, created_at FROM entities "
            "WHERE entity_id = ?",
            (eid,),
        ).fetchone()
        if row is None:
            return None
        record = dict(row)
        with contextlib.suppress(json.JSONDecodeError):
            record["metadata"] = json.loads(record["metadata"])
        return record

    def list_entities(
        self, *, kind: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        sql = "SELECT entity_id, kind, label, metadata, created_at FROM entities"
        params: list[Any] = []
        if kind:
            sql += " WHERE kind = ?"
            params.append((kind or "").strip().lower())
        sql += " ORDER BY created_at DESC, entity_id LIMIT ?"
        params.append(max(1, int(limit)))
        rows = [dict(row) for row in self.conn.execute(sql, params).fetchall()]
        for row in rows:
            row["metadata"] = _metadata_dict(row["metadata"])
        return rows

    def link(
        self, from_id: str, relation: str, to_id: str, *, note: str = ""
    ) -> dict[str, Any]:
        """Connect two registered entities. Idempotent; never a dangling edge."""
        src, _ = _parse_entity_id(from_id)
        dst, _ = _parse_entity_id(to_id)
        relation = _parse_relation(relation)
        if src == dst:
            raise KnowledgeError(f"{src} cannot link to itself; a self-link says nothing")
        known = {
            row["entity_id"]
            for row in self.conn.execute(
                "SELECT entity_id FROM entities WHERE entity_id IN (?, ?)", (src, dst)
            ).fetchall()
        }
        missing = [eid for eid in (src, dst) if eid not in known]
        if missing:
            raise KnowledgeError(
                f"unknown entity {', '.join(repr(item) for item in missing)}; register it "
                "with upsert_entity first, so a typo is an error rather than a node"
            )
        cursor = self.conn.execute(
            "INSERT INTO links(from_id, relation, to_id, note, created_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (src, relation, dst, note, _now()),
        )
        self.conn.commit()
        return {
            "from_id": src,
            "relation": relation,
            "to_id": dst,
            "created": bool(cursor.rowcount),
        }

    def unlink(self, from_id: str, relation: str, to_id: str) -> bool:
        src, _ = _parse_entity_id(from_id)
        dst, _ = _parse_entity_id(to_id)
        cursor = self.conn.execute(
            "DELETE FROM links WHERE from_id = ? AND relation = ? AND to_id = ?",
            (src, _parse_relation(relation), dst),
        )
        self.conn.commit()
        return bool(cursor.rowcount)

    def links(
        self,
        entity_id: str,
        *,
        direction: str = "both",
        relation: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Edges touching one entity, with both labels. `direction` is in/out/both."""
        eid, _ = _parse_entity_id(entity_id)
        if direction not in ("in", "out", "both"):
            raise KnowledgeError("direction must be 'in', 'out' or 'both'")
        sql = (
            "SELECT l.from_id, l.relation, l.to_id, l.note, l.created_at, "
            "       f.label AS from_label, t.label AS to_label "
            "FROM links l "
            "JOIN entities f ON f.entity_id = l.from_id "
            "JOIN entities t ON t.entity_id = l.to_id WHERE "
        )
        if direction == "out":
            sql += "l.from_id = ?"
        elif direction == "in":
            sql += "l.to_id = ?"
        else:
            sql += "(l.from_id = ? OR l.to_id = ?)"
        params: list[Any] = [eid] if direction != "both" else [eid, eid]
        if relation:
            sql += " AND l.relation = ?"
            params.append(_parse_relation(relation))
        sql += " ORDER BY l.created_at DESC, l.relation LIMIT ?"
        params.append(max(1, int(limit)))
        rows = [dict(row) for row in self.conn.execute(sql, params).fetchall()]
        for row in rows:
            row["direction"] = "out" if row["from_id"] == eid else "in"
        return rows

    def links_by_relation(self, relation: str, *, limit: int = 5000) -> list[dict[str, Any]]:
        """Every edge with one relation. Used to aggregate, not to browse."""
        rows = self.conn.execute(
            "SELECT from_id, relation, to_id, note, created_at FROM links "
            "WHERE relation = ? ORDER BY created_at DESC LIMIT ?",
            (_parse_relation(relation), max(1, int(limit))),
        ).fetchall()
        return [dict(row) for row in rows]

    def forget_entity(self, entity_id: str) -> bool:
        """Delete an entity and, by cascade, every edge that touched it."""
        eid, _ = _parse_entity_id(entity_id)
        cursor = self.conn.execute("DELETE FROM entities WHERE entity_id = ?", (eid,))
        self.conn.commit()
        return bool(cursor.rowcount)

    def merge_entities(self, source: str, target: str) -> dict[str, Any]:
        """Fold a duplicate id into the canonical one, then delete the duplicate.

        Edges are rewritten to the target first, so nothing is lost; a rewrite that
        would create a self-link (both ends become the target) is dropped, because
        the schema refuses it anyway.
        """
        src, _ = _parse_entity_id(source)
        dst, _ = _parse_entity_id(target)
        if src == dst:
            raise KnowledgeError("cannot merge an entity into itself")
        missing = [
            eid
            for eid in (src, dst)
            if self.conn.execute(
                "SELECT 1 FROM entities WHERE entity_id = ?", (eid,)
            ).fetchone()
            is None
        ]
        if missing:
            raise KnowledgeError(f"unknown entity {', '.join(missing)}")
        source_row = self.conn.execute(
            "SELECT label, metadata FROM entities WHERE entity_id = ?", (src,)
        ).fetchone()
        target_row = self.conn.execute(
            "SELECT label, metadata FROM entities WHERE entity_id = ?", (dst,)
        ).fetchone()
        assert source_row is not None and target_row is not None
        label = str(target_row["label"] or source_row["label"] or "")
        metadata = {**_metadata_dict(source_row["metadata"]), **_metadata_dict(target_row["metadata"])}
        rewritten = 0
        edges = self.conn.execute(
            "SELECT from_id, relation, to_id, note, created_at FROM links "
            "WHERE from_id = ? OR to_id = ?",
            (src, src),
        ).fetchall()
        for edge in edges:
            new_from = dst if edge["from_id"] == src else edge["from_id"]
            new_to = dst if edge["to_id"] == src else edge["to_id"]
            if new_from == new_to:
                continue
            cursor = self.conn.execute(
                "INSERT INTO links(from_id, relation, to_id, note, created_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (new_from, edge["relation"], new_to, edge["note"], edge["created_at"]),
            )
            rewritten += int(cursor.rowcount)
        self.conn.execute(
            "UPDATE entities SET label = ?, metadata = ? WHERE entity_id = ?",
            (label, json.dumps(metadata, sort_keys=True), dst),
        )
        self.conn.execute("DELETE FROM links WHERE from_id = ? OR to_id = ?", (src, src))
        self.conn.execute("DELETE FROM entities WHERE entity_id = ?", (src,))
        self.conn.commit()
        return {"source": src, "target": dst, "links": rewritten}

    # -- rules -------------------------------------------------------------
    def add_rule(
        self,
        category: str,
        rule_text: str,
        *,
        source_reflection_id: int | None = None,
        embedding: Sequence[float] | None = None,
    ) -> int:
        """Store one rule. Returns its id; refuses an unknown category."""
        category = (category or "").strip()
        rule_text = " ".join((rule_text or "").split())
        if category not in rule_categories():
            raise KnowledgeError(
                f"unknown rule category {category!r}; allowed: {', '.join(rule_categories())}"
            )
        if not rule_text:
            raise KnowledgeError("a rule needs text")
        if not rule_text.isascii():
            raise KnowledgeError("rules must be plain ASCII so FTS5 tokenises them predictably")

        vector = self._checked_vector(embedding)
        cursor = self.conn.execute(
            "INSERT INTO system_rules(category, rule_text, created_at, source_reflection_id, embedded) "
            "VALUES (?, ?, ?, ?, ?)",
            (category, rule_text, _now(), source_reflection_id, int(vector is not None)),
        )
        rule_id = int(cursor.lastrowid or 0)
        if vector is not None:
            assert self.vector_enabled  # _checked_vector guarantees it
            self.conn.execute(
                "INSERT INTO system_rules_vec(rule_id, embedding) VALUES (?, ?)",
                (rule_id, _vector_bytes(vector)),
            )
        self.conn.commit()
        return rule_id

    def _checked_vector(self, embedding: Sequence[float] | None) -> Sequence[float] | None:
        if embedding is None:
            return None
        if not self.vector_enabled:
            raise KnowledgeError(
                "sqlite-vec is not loaded on this node, so a vector cannot be stored; "
                "store the rule without one or install sqlite-vec"
            )
        if len(embedding) != self.dimension:
            raise KnowledgeError(
                f"embedding has {len(embedding)} dimensions, the index has {self.dimension}"
            )
        return embedding

    def search_rules(
        self, query: str, *, limit: int = 10, category: str | None = None
    ) -> list[dict[str, Any]]:
        """Keyword search over the rule base, best match first."""
        sql = (
            "SELECT r.rule_id, r.category, r.rule_text, r.created_at, "
            "       bm25(system_rules_fts) AS score "
            "FROM system_rules_fts JOIN system_rules r ON r.rule_id = system_rules_fts.rowid "
            "WHERE system_rules_fts MATCH ?"
        )
        params: list[Any] = [_fts_query(query)]
        if category:
            sql += " AND r.category = ?"
            params.append(category)
        sql += " ORDER BY score LIMIT ?"
        params.append(max(1, int(limit)))
        try:
            rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            raise KnowledgeError(f"rule search failed: {exc}") from exc
        return [dict(row) for row in rows]

    def similar_rules(self, embedding: Sequence[float], *, limit: int = 5) -> list[dict[str, Any]]:
        if not self.vector_enabled:
            raise KnowledgeError(
                "vector search is unavailable: sqlite-vec is not loaded on this node. "
                "Use search_rules() for keyword retrieval."
            )
        vector = self._checked_vector(embedding)
        assert vector is not None
        rows = self.conn.execute(
            "SELECT v.rule_id, v.distance, r.category, r.rule_text, r.created_at "
            "FROM system_rules_vec v JOIN system_rules r ON r.rule_id = v.rule_id "
            "WHERE v.embedding MATCH ? AND k = ?",
            (_vector_bytes(vector), max(1, int(limit))),
        ).fetchall()
        return [dict(row) for row in rows]

    # -- documents ---------------------------------------------------------
    def add_document(
        self,
        doc_id: str,
        topic: str,
        content: str,
        *,
        persona_scope: str = "nebula",
        source: str = "",
        embedding: Sequence[float] | None = None,
    ) -> dict[str, Any]:
        """Insert or replace one document. One document, one FTS row, one vector."""
        doc_id = (doc_id or "").strip()
        if not doc_id:
            raise KnowledgeError("a document needs an id")
        if not (content or "").strip():
            raise KnowledgeError("a document needs content")
        persona_scope = canonical_persona(persona_scope)
        if persona_scope not in (*PERSONAS, "both"):
            raise KnowledgeError(f"persona_scope must be one of {', '.join(PERSONAS)}, 'both'")
        vector = self._checked_vector(embedding)

        existing = self.conn.execute(
            "SELECT id FROM memory_docs WHERE doc_id = ?", (doc_id,)
        ).fetchone()
        if existing is None:
            cursor = self.conn.execute(
                "INSERT INTO memory_docs(doc_id, topic, source, persona_scope, created_at, embedded) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (doc_id, topic, source, persona_scope, _now(), int(vector is not None)),
            )
            row_id = int(cursor.lastrowid or 0)
            inserted = True
        else:
            row_id = int(existing["id"])
            self.conn.execute(
                "UPDATE memory_docs SET topic = ?, source = ?, persona_scope = ?, "
                "created_at = ?, embedded = ? WHERE id = ?",
                (topic, source, persona_scope, _now(), int(vector is not None), row_id),
            )
            self.conn.execute("DELETE FROM memory_fts WHERE rowid = ?", (row_id,))
            inserted = False

        self.conn.execute(
            "INSERT INTO memory_fts(rowid, topic, content, persona_scope, timestamp) "
            "VALUES (?, ?, ?, ?, ?)",
            (row_id, topic, content, persona_scope, _now()),
        )
        if vector is not None:
            assert self.vector_enabled
            self.conn.execute("DELETE FROM memory_vec WHERE doc_row = ?", (row_id,))
            self.conn.execute(
                "INSERT INTO memory_vec(doc_row, embedding) VALUES (?, ?)",
                (row_id, _vector_bytes(vector)),
            )
        self.conn.commit()
        return {"doc_id": doc_id, "row": row_id, "inserted": inserted, "embedded": vector is not None}

    def search_documents(
        self, query: str, *, persona: str = "nebula", limit: int = 10
    ) -> list[dict[str, Any]]:
        """Keyword retrieval, persona-filtered before ranking.

        Sparky never receives a `nebula`-scoped row however well it matches
        (SOUL.md); Nebula may read every scope.
        """
        persona = canonical_persona(persona)
        if persona not in PERSONAS:
            raise KnowledgeError(f"persona must be one of {', '.join(PERSONAS)}")
        sql = (
            "SELECT d.doc_id, d.topic, d.source, d.persona_scope, d.created_at, "
            "       snippet(memory_fts, 1, '[', ']', '...', 12) AS snippet, "
            "       bm25(memory_fts) AS score "
            "FROM memory_fts JOIN memory_docs d ON d.id = memory_fts.rowid "
            "WHERE memory_fts MATCH ?"
        )
        params: list[Any] = [_fts_query(query)]
        if persona == "sparky":
            names = (*stored_names("sparky"), "both")  # rows saved under an old name still match
            sql += f" AND d.persona_scope IN ({', '.join('?' * len(names))})"
            params.extend(names)
        sql += " ORDER BY score LIMIT ?"
        params.append(max(1, int(limit)))
        try:
            rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            raise KnowledgeError(f"document search failed: {exc}") from exc
        return [dict(row) for row in rows]

    def similar_documents(
        self, embedding: Sequence[float], *, persona: str = "nebula", limit: int = 10
    ) -> list[dict[str, Any]]:
        if not self.vector_enabled:
            raise KnowledgeError(
                "vector search is unavailable: sqlite-vec is not loaded on this node. "
                "Use search_documents() for keyword retrieval."
            )
        persona = canonical_persona(persona)
        if persona not in PERSONAS:
            raise KnowledgeError(f"persona must be one of {', '.join(PERSONAS)}")
        vector = self._checked_vector(embedding)
        assert vector is not None
        # Over-fetch, then filter: the persona rule must not be violated by a
        # post-filter that runs out of rows.
        rows = self.conn.execute(
            "SELECT v.doc_row, v.distance, d.doc_id, d.topic, d.source, d.persona_scope "
            "FROM memory_vec v JOIN memory_docs d ON d.id = v.doc_row "
            "WHERE v.embedding MATCH ? AND k = ?",
            (_vector_bytes(vector), max(1, int(limit)) * 5),
        ).fetchall()
        allowed = {"nebula", *stored_names("sparky"), "both"} if persona == "nebula" else {*stored_names("sparky"), "both"}
        return [dict(row) for row in rows if row["persona_scope"] in allowed][: max(1, int(limit))]

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT d.doc_id, d.topic, d.source, d.persona_scope, d.created_at, f.content "
            "FROM memory_docs d LEFT JOIN memory_fts f ON f.rowid = d.id WHERE d.doc_id = ?",
            (doc_id,),
        ).fetchone()
        return None if row is None else dict(row)

    def delete_documents_by_source(self, source: str) -> int:
        """Delete all documents whose source matches *source*.

        Removes rows from ``memory_docs`` and their corresponding
        ``memory_fts`` rows.  Returns the number of rows deleted.
        """
        self.conn.execute(
            "DELETE FROM memory_fts WHERE rowid IN "
            "(SELECT id FROM memory_docs WHERE source = ?)",
            (source,),
        )
        doc_cursor = self.conn.execute(
            "DELETE FROM memory_docs WHERE source = ?",
            (source,),
        )
        docs_deleted = doc_cursor.rowcount
        self.conn.commit()
        return docs_deleted

    # -- cleaned memory copies ------------------------------------------------
    def put_clean(
        self,
        item_id: str,
        *,
        kind: str,
        persona_scope: str,
        source_hash: str,
        topic: str,
        content: str,
        status: str,
        reason: str,
        model: str,
    ) -> None:
        """Upsert a cleaned copy. FTS5 row exists only while status is 'ok'."""
        item_id = (item_id or "").strip()
        if not item_id:
            raise KnowledgeError("item_id is required")
        
        self.conn.execute(
            "INSERT OR REPLACE INTO memory_clean "
            "(item_id, kind, persona_scope, source_hash, topic, content, status, reason, model, cleaned_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (item_id, kind, persona_scope, source_hash, topic, content, status, reason, model, _now()),
        )
        
        # FTS5 row only for ok status
        self.conn.execute("DELETE FROM memory_clean_fts WHERE item_id = ?", (item_id,))
        if status == "ok":
            self.conn.execute(
                "INSERT INTO memory_clean_fts(item_id, topic, content) VALUES (?, ?, ?)",
                (item_id, topic, content),
            )
        
        self.conn.commit()

    def clean_item(self, item_id: str) -> dict[str, Any] | None:
        """Return the cleaned copy for item_id, or None if not found."""
        row = self.conn.execute(
            "SELECT item_id, kind, persona_scope, source_hash, topic, content, status, reason, model, cleaned_at "
            "FROM memory_clean WHERE item_id = ?",
            (item_id,),
        ).fetchone()
        return None if row is None else dict(row)

    def search_clean(
        self, query: str, *, persona: str, kinds: tuple[str, ...], limit: int
    ) -> list[dict[str, Any]]:
        """Search cleaned copies, persona-filtered, ok rows only, ranked by bm25."""
        persona = canonical_persona(persona)
        if persona not in PERSONAS:
            raise KnowledgeError(f"persona must be one of {', '.join(PERSONAS)}")
        
        sql = (
            "SELECT c.item_id, c.kind, c.topic, c.content, c.source_hash, c.status, "
            "       bm25(memory_clean_fts) AS score "
            "FROM memory_clean_fts JOIN memory_clean c ON c.item_id = memory_clean_fts.item_id "
            "WHERE memory_clean_fts MATCH ? AND c.status = 'ok'"
        )
        params: list[Any] = [_fts_query(query)]
        
        if persona == "sparky":
            names = (*stored_names("sparky"), "both")
            sql += f" AND c.persona_scope IN ({', '.join('?' * len(names))})"
            params.extend(names)
        
        if kinds:
            sql += f" AND c.kind IN ({', '.join('?' * len(kinds))})"
            params.extend(kinds)
        
        sql += " ORDER BY score LIMIT ?"
        params.append(max(1, int(limit)))
        
        try:
            rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            raise KnowledgeError(f"clean search failed: {exc}") from exc
        
        return [dict(row) for row in rows]

    def clean_sources(self) -> list[dict[str, Any]]:
        """List all documents and rules as clean sources."""
        sources: list[dict[str, Any]] = []
        
        # Documents
        doc_rows = self.conn.execute(
            "SELECT d.doc_id, d.persona_scope, d.topic, f.content FROM memory_docs d "
            "LEFT JOIN memory_fts f ON f.rowid = d.id"
        ).fetchall()
        for row in doc_rows:
            sources.append({
                "item_id": row["doc_id"],
                "kind": "doc",
                "persona_scope": row["persona_scope"],
                "topic": row["topic"],
                "content": row["content"] if row["content"] is not None else "",
            })
        
        # Rules
        rule_rows = self.conn.execute(
            "SELECT rule_id, category, rule_text FROM system_rules"
        ).fetchall()
        for row in rule_rows:
            sources.append({
                "item_id": f"rule:{row['rule_id']}",
                "kind": "rule",
                "persona_scope": "both",
                "topic": row["category"],
                "content": row["rule_text"],
            })
        
        return sources

    def clean_counts(self) -> dict[str, int]:
        """Return counts of cleaned items by status."""
        rows = self.conn.execute(
            "SELECT status, COUNT(*) as count FROM memory_clean GROUP BY status"
        ).fetchall()
        return {row["status"]: row["count"] for row in rows}

    # -- verification telemetry (owned by the gate; read-only here) --------
    def recent_failures(self, *, since_iso: str, limit: int = 60) -> list[dict[str, Any]]:
        """Failed verification attempts, newest first. Empty if the gate never ran."""
        try:
            rows = self.conn.execute(
                "SELECT timestamp, language, attempt, error_snippet, model, task_id "
                "FROM verification_logs WHERE passed = 0 AND timestamp >= ? "
                "ORDER BY timestamp DESC LIMIT ?",
                (since_iso, max(1, int(limit))),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [dict(row) for row in rows]

    # -- maintenance -------------------------------------------------------
    def checkpoint(self, mode: str = "TRUNCATE") -> dict[str, Any]:
        """Fold the WAL back into the database. Called by the daily refresh."""
        allowed = {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}
        if mode.upper() not in allowed:
            raise KnowledgeError(f"checkpoint mode must be one of {', '.join(sorted(allowed))}")
        row = self.conn.execute(f"PRAGMA wal_checkpoint({mode.upper()})").fetchone()
        # (busy, log frames, checkpointed frames)
        return {"busy": bool(row[0]), "log_frames": int(row[1]), "checkpointed": int(row[2])}

    def optimize(self) -> None:
        self.conn.execute("PRAGMA optimize")

    def stats(self) -> dict[str, Any]:
        def count(table: str) -> int | None:
            try:
                return int(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            except sqlite3.OperationalError:
                return None

        size = self.path.stat().st_size if self.path.exists() else 0
        return {
            "path": str(self.path),
            "size_bytes": size,
            "schema_version": SCHEMA_VERSION,
            "dimension": self.dimension,
            "vector_enabled": self.vector_enabled,
            "rules": count("system_rules"),
            "documents": count("memory_docs"),
            "entities": count("entities"),
            "links": count("links"),
            **{key: count(table) for key, table in EXTRA_COUNTS.items()},
            "failed_verifications": count("verification_logs"),
        }


def ensure_schema(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Create the schema on a fresh node. Used by `faraday_ops memory --init`."""
    _ensure_shop()
    with Knowledge(path) as knowledge:
        return knowledge.stats()


_installed_registry: plugin_api.Registry | None = None


def _ensure_extensions() -> None:
    global _installed_registry
    registry = plugin_api.active()
    if registry is _installed_registry:
        return
    _installed_registry = registry
    for extension in registry.knowledge_extensions.values():
        extension(sys.modules[__name__])


_ensure_shop = _ensure_extensions

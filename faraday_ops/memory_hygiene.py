"""Deterministic deduplication and stale-entry archival for knowledge.db."""
from __future__ import annotations

import math
import sqlite3
import struct
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from .knowledge import Knowledge

DEFAULT_SIMILARITY_THRESHOLD = 0.92
DEFAULT_MAX_AGE_DAYS = 90.0
DEFAULT_PROTECTED_SOURCES = ("owner", "decision", "pinned", "seed")


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Cosine similarity in [-1.0, 1.0]; returns 0.0 when either norm is zero."""
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b, strict=True):
        dot += a * b
        norm_a += a * a
        norm_b += b * b
    denom = math.sqrt(norm_a) * math.sqrt(norm_b)
    return (dot / denom) if denom > 0.0 else 0.0


def _unpack_vector(blob: bytes | memoryview) -> tuple[float, ...]:
    raw = bytes(blob)
    if not raw or len(raw) % 4 != 0:
        return ()
    return struct.unpack(f"<{len(raw) // 4}f", raw)


def _norm_text(text: str) -> str:
    return " ".join((text or "").casefold().split())


def _parse_iso_ts(raw: str | None) -> float | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def _delete_doc_rows(kb: Knowledge, row_ids: Sequence[int]) -> None:
    if not row_ids:
        return
    for row_id in row_ids:
        kb.conn.execute("DELETE FROM memory_fts WHERE rowid = ?", (row_id,))
        if kb.vector_enabled:
            kb.conn.execute("DELETE FROM memory_vec WHERE doc_row = ?", (row_id,))
        kb.conn.execute("DELETE FROM memory_docs WHERE id = ?", (row_id,))


def dedup_documents(
    kb: Knowledge,
    *,
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    dry_run: bool = False,
    protected_sources: Sequence[str] = DEFAULT_PROTECTED_SOURCES,
) -> dict[str, Any]:
    """Remove duplicate or near-duplicate documents within the same persona_scope and source.

    Copies from different sources are kept (learn_store holds one document per provider, so
    forgetting one provider must not remove the fact), and protected sources are never deleted.

    Newest document (highest ``created_at``, then ``id``) wins. Always runs exact
    normalized-text deduplication; when ``kb.vector_enabled`` is True, also
    merges pairs whose ``memory_vec`` cosine similarity >= ``similarity_threshold``.
    """
    rows = kb.conn.execute(
        "SELECT d.id, d.doc_id, d.topic, d.source, d.persona_scope, d.created_at, f.content "
        "FROM memory_docs d LEFT JOIN memory_fts f ON f.rowid = d.id "
        "ORDER BY d.created_at DESC, d.id DESC"
    ).fetchall()

    vectors: dict[int, tuple[float, ...]] = {}
    if kb.vector_enabled:
        try:
            for vrow in kb.conn.execute("SELECT doc_row, embedding FROM memory_vec").fetchall():
                vec = _unpack_vector(vrow["embedding"])
                if vec:
                    vectors[int(vrow["doc_row"])] = vec
        except sqlite3.Error:
            vectors = {}

    protected = {s.casefold() for s in protected_sources}
    kept_by_scope: dict[tuple[str, str], list[dict[str, Any]]] = {}
    seen_text_by_scope: dict[tuple[str, str], set[str]] = {}
    remove_ids: list[int] = []
    removed_doc_ids: list[str] = []

    for row in rows:
        row_id = int(row["id"])
        doc_id = str(row["doc_id"])
        source = str(row["source"] or "").strip()
        if source.casefold() in protected:
            continue
        scope = (str(row["persona_scope"] or "nebula"), source)
        norm = _norm_text(f"{row['topic'] or ''} {row['content'] or ''}")

        seen_texts = seen_text_by_scope.setdefault(scope, set())
        if norm and norm in seen_texts:
            remove_ids.append(row_id)
            removed_doc_ids.append(doc_id)
            continue

        vec = vectors.get(row_id)
        kept = kept_by_scope.setdefault(scope, [])
        duplicate_vec = False
        if vec is not None:
            for prior in kept:
                pvec = prior.get("vec")
                if pvec is not None and cosine_similarity(vec, pvec) >= similarity_threshold:
                    duplicate_vec = True
                    break
        if duplicate_vec:
            remove_ids.append(row_id)
            removed_doc_ids.append(doc_id)
            continue

        if norm:
            seen_texts.add(norm)
        kept.append({"id": row_id, "doc_id": doc_id, "vec": vec})

    if remove_ids and not dry_run:
        _delete_doc_rows(kb, remove_ids)
        kb.conn.commit()
    return {
        "scanned": len(rows),
        "deduped": len(remove_ids),
        "removed_doc_ids": removed_doc_ids,
        "dry_run": dry_run,
    }


def _ensure_archive_table(kb: Knowledge) -> None:
    kb.conn.execute(
        """
        CREATE TABLE IF NOT EXISTS archived_memory_docs (
            doc_id TEXT PRIMARY KEY,
            topic TEXT NOT NULL,
            source TEXT NOT NULL,
            persona_scope TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL,
            archived_at TEXT NOT NULL
        )
        """
    )


def archive_stale_documents(
    kb: Knowledge,
    *,
    max_age_days: float = DEFAULT_MAX_AGE_DAYS,
    now: float | None = None,
    dry_run: bool = False,
    protected_sources: Sequence[str] = DEFAULT_PROTECTED_SOURCES,
) -> dict[str, Any]:
    """Archive non-protected documents older than ``max_age_days`` out of active search."""
    moment = now if now is not None else time.time()
    cutoff = moment - max(0.0, float(max_age_days)) * 86400.0
    protected = {s.casefold() for s in protected_sources}

    rows = kb.conn.execute(
        "SELECT d.id, d.doc_id, d.topic, d.source, d.persona_scope, d.created_at, f.content "
        "FROM memory_docs d LEFT JOIN memory_fts f ON f.rowid = d.id"
    ).fetchall()

    stale: list[dict[str, Any]] = []
    for row in rows:
        source = str(row["source"] or "").strip()
        if source.casefold() in protected:
            continue
        ts = _parse_iso_ts(row["created_at"])
        if ts is None or ts >= cutoff:
            continue
        stale.append(dict(row))

    if stale and not dry_run:
        _ensure_archive_table(kb)
        archived_at = datetime.fromtimestamp(moment, tz=UTC).isoformat()
        for row in stale:
            kb.conn.execute(
                "INSERT OR REPLACE INTO archived_memory_docs "
                "(doc_id, topic, source, persona_scope, content, created_at, archived_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    row["doc_id"],
                    row["topic"] or "",
                    row["source"] or "",
                    row["persona_scope"] or "nebula",
                    row["content"] or "",
                    row["created_at"] or "",
                    archived_at,
                ),
            )
        _delete_doc_rows(kb, [int(row["id"]) for row in stale])
        kb.conn.commit()

    return {
        "scanned": len(rows),
        "archived": len(stale),
        "archived_doc_ids": [str(row["doc_id"]) for row in stale],
        "dry_run": dry_run,
    }


def run(
    kb: Knowledge,
    *,
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    max_age_days: float = DEFAULT_MAX_AGE_DAYS,
    now: float | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run deduplication followed by stale-document archival."""
    dedup = dedup_documents(kb, similarity_threshold=similarity_threshold, dry_run=dry_run)
    arch = archive_stale_documents(kb, max_age_days=max_age_days, now=now, dry_run=dry_run)
    return {"dedup": dedup, "archive": arch}

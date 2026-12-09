"""Hermetic tests for faraday_ops.memory_hygiene (dedup + stale archival)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from faraday_ops import memory_hygiene
from faraday_ops.knowledge import Knowledge


def test_dedup_exact_content_respects_persona_scope(tmp_path: Path) -> None:
    db = tmp_path / "knowledge.db"
    with Knowledge(db, load_vector=False) as kb:
        kb.add_document("d1", "llama", "llama-swap listens on 8080", persona_scope="sparky")
        kb.add_document("d2", "llama", "  llama-swap   listens on 8080 ", persona_scope="sparky")
        kb.add_document("d3", "llama", "llama-swap listens on 8080", persona_scope="nebula")

        res = memory_hygiene.dedup_documents(kb)
        assert res["deduped"] == 1
        assert res["removed_doc_ids"] == ["d1"]
        assert kb.get_document("d2") is not None
        assert kb.get_document("d3") is not None


def test_dedup_vector_cosine_threshold(tmp_path: Path) -> None:
    db = tmp_path / "knowledge.db"
    with Knowledge(db, dimension=4, load_vector=True) as kb:
        if not kb.vector_enabled:
            return
        v_old = [1.0, 0.0, 0.0, 0.0]
        v_near = [0.99, 0.14, 0.0, 0.0]  # cosine > 0.99
        v_far = [0.0, 1.0, 0.0, 0.0]
        kb.add_document("v1", "t1", "first phrasing about moe", persona_scope="nebula", embedding=v_old)
        kb.add_document("v2", "t2", "second phrasing about moe", persona_scope="nebula", embedding=v_near)
        kb.add_document("v3", "t3", "unrelated topic", persona_scope="nebula", embedding=v_far)

        res = memory_hygiene.dedup_documents(kb, similarity_threshold=0.92)
        assert res["deduped"] == 1
        assert res["removed_doc_ids"] == ["v1"]
        assert kb.get_document("v2") is not None
        assert kb.get_document("v3") is not None


def test_archive_stale_documents_preserves_protected_sources(tmp_path: Path) -> None:
    db = tmp_path / "knowledge.db"
    now = datetime(2026, 12, 8, tzinfo=UTC)
    old_iso = (now - timedelta(days=120)).isoformat()
    fresh_iso = (now - timedelta(days=10)).isoformat()

    with Knowledge(db, load_vector=False) as kb:
        kb.add_document("old-ephemeral", "note", "temporary note", source="session_extract")
        kb.add_document("old-owner", "pref", "owner preference", source="owner")
        kb.add_document("fresh-ephemeral", "note2", "recent note", source="session_extract")
        kb.conn.execute(
            "UPDATE memory_docs SET created_at = ? WHERE doc_id IN ('old-ephemeral', 'old-owner')",
            (old_iso,),
        )
        kb.conn.execute(
            "UPDATE memory_docs SET created_at = ? WHERE doc_id = 'fresh-ephemeral'",
            (fresh_iso,),
        )
        kb.conn.commit()

        res = memory_hygiene.archive_stale_documents(kb, max_age_days=90.0, now=now.timestamp())
        assert res["archived"] == 1
        assert res["archived_doc_ids"] == ["old-ephemeral"]
        assert kb.get_document("old-ephemeral") is None
        assert kb.get_document("old-owner") is not None
        assert kb.get_document("fresh-ephemeral") is not None
        archived = kb.conn.execute("SELECT doc_id, content FROM archived_memory_docs").fetchall()
        assert [(r["doc_id"], r["content"]) for r in archived] == [("old-ephemeral", "temporary note")]


def test_cosine_similarity_and_vector_unpacking() -> None:
    import struct

    assert round(memory_hygiene.cosine_similarity([1.0, 0.0], [1.0, 0.0]), 4) == 1.0
    assert memory_hygiene.cosine_similarity([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert memory_hygiene.cosine_similarity([], []) == 0.0
    packed = struct.pack("<3f", 0.5, 0.25, -0.5)
    unpacked = memory_hygiene._unpack_vector(packed)
    assert len(unpacked) == 3 and round(unpacked[0], 4) == 0.5


def test_dedup_keeps_the_same_fact_from_two_sources(tmp_path: Path) -> None:
    # learn_store keeps one document per provider; forgetting one provider must not drop the fact.
    with Knowledge(tmp_path / "knowledge.db", load_vector=False) as kb:
        kb.add_document("learn-claude", "port", "llama-swap listens on 8080", source="learn:claude")
        kb.add_document("learn-codex", "port", "llama-swap listens on 8080", source="learn:codex")

        res = memory_hygiene.dedup_documents(kb)

        assert res["deduped"] == 0
        assert kb.get_document("learn-claude") is not None
        assert kb.get_document("learn-codex") is not None


def test_dedup_never_deletes_a_protected_document(tmp_path: Path) -> None:
    with Knowledge(tmp_path / "knowledge.db", load_vector=False) as kb:
        kb.add_document("owner-1", "rule", "never push on fridays", source="owner")
        kb.add_document("owner-2", "rule", "never push on fridays", source="owner")

        res = memory_hygiene.dedup_documents(kb)

        assert res["deduped"] == 0
        assert kb.get_document("owner-1") is not None

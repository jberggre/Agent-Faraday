"""The knowledge base: schema, FTS5, persona filter, optional vectors.

The vector tests are skipped only when `sqlite-vec` genuinely cannot load on the
machine running the suite; the refusal path is tested unconditionally, because
"no vectors" must be a stated result rather than a silent zero-vector answer.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from faraday_ops.knowledge import (
    RULE_CATEGORIES,
    Knowledge,
    KnowledgeError,
    ensure_schema,
    resolve_db_path,
)

VECTOR_OK = pytest.mark.skipif(
    not Knowledge(":memory:", dimension=4).vector_enabled, reason="sqlite-vec not loadable here"
)


@pytest.fixture()
def kb(tmp_path: Path):
    with Knowledge(tmp_path / "knowledge.db") as knowledge:
        yield knowledge


# -- schema ---------------------------------------------------------------
def test_schema_creates_the_tables_the_loop_needs(tmp_path: Path):
    stats = ensure_schema(tmp_path / "knowledge.db")
    assert stats["rules"] == 0
    assert stats["documents"] == 0
    assert stats["dimension"] == 768
    with sqlite3.connect(tmp_path / "knowledge.db") as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','trigger')")}
    assert {"system_rules", "system_rules_fts", "memory_docs", "memory_fts", "schema_meta"} <= names
    assert {"system_rules_ai", "system_rules_ad", "system_rules_au"} <= names


def test_dimension_is_recorded_and_a_change_is_refused(tmp_path: Path):
    path = tmp_path / "knowledge.db"
    with Knowledge(path) as knowledge:
        assert knowledge.dimension == 768
    with pytest.raises(KnowledgeError, match="768"):
        Knowledge(path, dimension=384)


def test_resolve_db_path_honours_the_environment(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DB", str(tmp_path / "env.db"))
    assert resolve_db_path() == tmp_path / "env.db"
    assert resolve_db_path(str(tmp_path / "arg.db")) == tmp_path / "arg.db"


# -- rules ----------------------------------------------------------------
def test_rule_is_stored_and_found_by_keyword(kb: Knowledge):
    rule_id = kb.add_rule("cad_geometry", "Always set fn to 60 on cylindrical OpenSCAD cutouts")
    assert rule_id > 0
    rows = kb.search_rules("cylindrical")
    assert [row["rule_id"] for row in rows] == [rule_id]
    assert rows[0]["category"] == "cad_geometry"


def test_category_filter_applies(kb: Knowledge):
    kb.add_rule("python_style", "Use pathlib instead of string concatenation for paths")
    kb.add_rule("cad_geometry", "Use pathlib only when the file is a path, never for geometry")
    assert len(kb.search_rules("pathlib")) == 2
    assert len(kb.search_rules("pathlib", category="cad_geometry")) == 1


def test_unknown_category_is_refused(kb: Knowledge):
    with pytest.raises(KnowledgeError, match="unknown rule category"):
        kb.add_rule("general_advice", "Be careful with things")
    assert set(RULE_CATEGORIES) >= {"cad_geometry", "python_style", "hardware_limit"}


def test_non_ascii_rule_is_refused(kb: Knowledge):
    with pytest.raises(KnowledgeError, match="ASCII"):
        kb.add_rule("python_style", "Always use the \u00b5 symbol in names")


def test_search_with_no_words_raises(kb: Knowledge):
    with pytest.raises(KnowledgeError, match="no searchable words"):
        kb.search_rules("  !!!  ")


# -- documents ------------------------------------------------------------
def test_documents_are_persona_filtered_before_ranking(kb: Knowledge):
    kb.add_document("infra-1", "thermal", "The GPU hit 84 C during indexing", persona_scope="nebula")
    kb.add_document("shop-1", "orders", "Duck soap dish is printing for Casey", persona_scope="buddy")
    kb.add_document("shared-1", "hours", "Studio hours are 9 to 5", persona_scope="both")

    buddy = kb.search_documents("duck", persona="buddy")
    assert [row["doc_id"] for row in buddy] == ["shop-1"]

    # A nebula row must never reach Buddy, even when the words match better.
    assert kb.search_documents("GPU indexing", persona="buddy") == []
    assert [row["doc_id"] for row in kb.search_documents("GPU indexing", persona="nebula")] == ["infra-1"]
    assert {row["doc_id"] for row in kb.search_documents("hours", persona="buddy")} == {"shared-1"}


def test_reindexing_a_document_replaces_its_content(kb: Knowledge):
    kb.add_document("doc-1", "queue", "Paint is cosmic blue", persona_scope="nebula")
    again = kb.add_document("doc-1", "queue", "Paint is matte white", persona_scope="nebula")
    assert again["inserted"] is False
    assert kb.search_documents("cosmic", persona="nebula") == []
    assert len(kb.search_documents("matte", persona="nebula")) == 1
    assert kb.stats()["documents"] == 1


def test_document_requires_content_and_a_known_scope(kb: Knowledge):
    with pytest.raises(KnowledgeError, match="content"):
        kb.add_document("doc-2", "topic", "   ")
    with pytest.raises(KnowledgeError, match="persona_scope"):
        kb.add_document("doc-3", "topic", "text", persona_scope="public")


def test_get_document_returns_the_source_text(kb: Knowledge):
    kb.add_document("doc-4", "manual", "Retention is zero for camera frames", source="/docs/privacy.md")
    document = kb.get_document("doc-4")
    assert document is not None
    assert document["source"] == "/docs/privacy.md"
    assert "Retention" in document["content"]
    assert kb.get_document("absent") is None


# -- vectors --------------------------------------------------------------
def test_vector_storage_refuses_without_the_extension(tmp_path: Path):
    with Knowledge(tmp_path / "knowledge.db", load_vector=False) as knowledge:
        assert knowledge.vector_enabled is False
        with pytest.raises(KnowledgeError, match="sqlite-vec"):
            knowledge.add_rule("python_style", "Verify before delivery", embedding=[0.0] * 768)
        with pytest.raises(KnowledgeError, match="unavailable"):
            knowledge.similar_rules([0.0] * 768)


def test_wrong_dimension_is_refused_by_the_index(tmp_path: Path):
    with Knowledge(tmp_path / "knowledge.db") as knowledge:
        if not knowledge.vector_enabled:
            pytest.skip("sqlite-vec not loadable here")
        with pytest.raises(KnowledgeError, match="dimensions"):
            knowledge.add_rule("python_style", "Verify before delivery", embedding=[0.0] * 10)


@VECTOR_OK
def test_similar_rules_returns_a_distance(tmp_path: Path):
    with Knowledge(tmp_path / "knowledge.db", dimension=4) as knowledge:
        rule_id = knowledge.add_rule("routing", "Route CAD work to the builder", embedding=[1.0, 0.0, 0.0, 0.0])
        knowledge.add_rule("routing", "Route ledger work to the builder", embedding=[0.0, 1.0, 0.0, 0.0])
        rows = knowledge.similar_rules([0.9, 0.1, 0.0, 0.0], limit=1)
    assert rows[0]["rule_id"] == rule_id
    assert rows[0]["distance"] == pytest.approx(0.0, abs=0.2)


# -- telemetry and maintenance -------------------------------------------
def test_recent_failures_is_empty_when_the_gate_never_ran(kb: Knowledge):
    assert kb.recent_failures(since_iso="2026-01-01T00:00:00+00:00") == []


def test_checkpoint_reports_frames_and_rejects_a_bad_mode(kb: Knowledge):
    report = kb.checkpoint()
    assert set(report) == {"busy", "log_frames", "checkpointed"}
    with pytest.raises(KnowledgeError, match="checkpoint mode"):
        kb.checkpoint("DESTRUCTIVE")


# -- entities and links ---------------------------------------------------
def test_relation_is_validated_and_unlink_removes_the_edge(kb: Knowledge):
    kb.upsert_entity("decision:d-012")
    kb.upsert_entity("rule:7")

    with pytest.raises(KnowledgeError, match="snake_case"):
        kb.link("rule:7", "Produced By", "decision:d-012")
    kb.link("rule:7", "derived_from", "decision:d-012")

    assert kb.unlink("rule:7", "derived_from", "decision:d-012") is True
    assert kb.unlink("rule:7", "derived_from", "decision:d-012") is False
    assert kb.links("rule:7") == []

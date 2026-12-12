"""Tests for the memory_clean table and search_clean method."""
import sqlite3
from faraday_ops.knowledge import Knowledge


def test_put_and_get_clean_copy(tmp_path):
    db_path = tmp_path / "test.db"
    kb = Knowledge(db_path)
    
    kb.put_clean(
        "doc-1",
        kind="doc",
        persona_scope="nebula",
        source_hash="h1",
        topic="Testing",
        content="Run the fast tier first.",
        status="ok",
        reason="",
        model="m"
    )
    
    result = kb.clean_item("doc-1")
    assert result is not None
    assert result["item_id"] == "doc-1"
    assert result["kind"] == "doc"
    assert result["persona_scope"] == "nebula"
    assert result["source_hash"] == "h1"
    assert result["topic"] == "Testing"
    assert result["content"] == "Run the fast tier first."
    assert result["status"] == "ok"
    assert result["reason"] == ""
    assert result["model"] == "m"
    assert result["cleaned_at"] != ""


def test_put_clean_replaces_the_old_copy(tmp_path):
    db_path = tmp_path / "test.db"
    kb = Knowledge(db_path)
    
    kb.put_clean(
        "doc-1",
        kind="doc",
        persona_scope="nebula",
        source_hash="h1",
        topic="Testing",
        content="Run the fast tier first.",
        status="ok",
        reason="",
        model="m"
    )
    
    kb.put_clean(
        "doc-1",
        kind="doc",
        persona_scope="nebula",
        source_hash="h2",
        topic="Testing",
        content="Use the slow tier for complex tasks.",
        status="ok",
        reason="",
        model="m"
    )
    
    result = kb.clean_item("doc-1")
    assert result["content"] == "Use the slow tier for complex tasks."
    assert result["source_hash"] == "h2"
    
    results = kb.search_clean("slow tier", persona="nebula", kinds=("doc",), limit=5)
    assert len(results) == 1
    assert results[0]["content"] == "Use the slow tier for complex tasks."
    
    results = kb.search_clean("fast tier", persona="nebula", kinds=("doc",), limit=5)
    assert len(results) == 1
    assert results[0]["content"] == "Use the slow tier for complex tasks."


def test_search_clean_finds_only_ok_rows(tmp_path):
    db_path = tmp_path / "test.db"
    kb = Knowledge(db_path)
    
    kb.put_clean(
        "doc-1",
        kind="doc",
        persona_scope="nebula",
        source_hash="h1",
        topic="Testing",
        content="Run the fast tier first.",
        status="ok",
        reason="",
        model="m"
    )
    
    kb.put_clean(
        "doc-2",
        kind="doc",
        persona_scope="nebula",
        source_hash="h2",
        topic="Testing",
        content="Run the fast tier first.",
        status="dropped",
        reason="test",
        model="m"
    )
    
    results = kb.search_clean("fast tier", persona="nebula", kinds=("doc",), limit=5)
    assert len(results) == 1
    assert results[0]["item_id"] == "doc-1"
    assert results[0]["status"] == "ok"


def test_search_clean_filters_persona(tmp_path):
    db_path = tmp_path / "test.db"
    kb = Knowledge(db_path)
    
    kb.put_clean(
        "doc-1",
        kind="doc",
        persona_scope="nebula",
        source_hash="h1",
        topic="Testing",
        content="Run the fast tier first.",
        status="ok",
        reason="",
        model="m"
    )
    
    results = kb.search_clean("fast tier", persona="sparky", kinds=("doc",), limit=5)
    assert len(results) == 0
    
    results = kb.search_clean("fast tier", persona="nebula", kinds=("doc",), limit=5)
    assert len(results) == 1


def test_search_clean_kinds(tmp_path):
    db_path = tmp_path / "test.db"
    kb = Knowledge(db_path)
    
    kb.put_clean(
        "rule-1",
        kind="rule",
        persona_scope="both",
        source_hash="h1",
        topic="category",
        content="Always use the fast tier.",
        status="ok",
        reason="",
        model="m"
    )
    
    results = kb.search_clean("fast tier", persona="nebula", kinds=("rule",), limit=5)
    assert len(results) == 1
    assert results[0]["kind"] == "rule"
    
    results = kb.search_clean("fast tier", persona="nebula", kinds=("doc",), limit=5)
    assert len(results) == 0


def test_search_clean_tolerates_odd_queries(tmp_path):
    db_path = tmp_path / "test.db"
    kb = Knowledge(db_path)
    
    kb.put_clean(
        "doc-1",
        kind="doc",
        persona_scope="nebula",
        source_hash="h1",
        topic="Testing",
        content="Run the fast tier first.",
        status="ok",
        reason="",
        model="m"
    )
    
    results = kb.search_clean('he said "x" AND (', persona="nebula", kinds=("doc",), limit=5)
    assert isinstance(results, list)


def test_clean_sources_lists_docs_and_rules(tmp_path):
    db_path = tmp_path / "test.db"
    kb = Knowledge(db_path)
    
    doc_result = kb.add_document(
        "doc-1",
        topic="Testing",
        content="This is a test document.",
        persona_scope="nebula"
    )
    doc_id = doc_result["doc_id"]
    
    rule_id = kb.add_rule(
        category="routing",
        rule_text="Always use the fast tier first."
    )
    
    sources = kb.clean_sources()
    assert len(sources) == 2
    
    doc_source = next(s for s in sources if s["kind"] == "doc")
    assert doc_source["item_id"] == doc_id
    assert doc_source["kind"] == "doc"
    assert doc_source["persona_scope"] == "nebula"
    assert doc_source["topic"] == "Testing"
    assert doc_source["content"] == "This is a test document."
    
    rule_source = next(s for s in sources if s["kind"] == "rule")
    assert rule_source["item_id"] == f"rule:{rule_id}"
    assert rule_source["kind"] == "rule"
    assert rule_source["persona_scope"] == "both"
    assert rule_source["topic"] == "routing"
    assert rule_source["content"] == "Always use the fast tier first."


def test_clean_counts(tmp_path):
    db_path = tmp_path / "test.db"
    kb = Knowledge(db_path)
    
    kb.put_clean(
        "doc-1",
        kind="doc",
        persona_scope="nebula",
        source_hash="h1",
        topic="Testing",
        content="Content 1",
        status="ok",
        reason="",
        model="m"
    )
    
    kb.put_clean(
        "doc-2",
        kind="doc",
        persona_scope="nebula",
        source_hash="h2",
        topic="Testing",
        content="Content 2",
        status="dropped",
        reason="test",
        model="m"
    )
    
    counts = kb.clean_counts()
    assert counts == {"ok": 1, "dropped": 1}


def test_old_database_gets_the_table(tmp_path):
    db_path = tmp_path / "test.db"
    
    kb = Knowledge(db_path)
    kb.put_clean(
        "doc-1",
        kind="doc",
        persona_scope="nebula",
        source_hash="h1",
        topic="Testing",
        content="Content",
        status="ok",
        reason="",
        model="m"
    )
    
    conn = sqlite3.connect(db_path)
    conn.execute("DROP TABLE memory_clean")
    conn.execute("DROP TABLE memory_clean_fts")
    conn.execute("PRAGMA user_version = 5")
    conn.commit()
    conn.close()
    
    kb2 = Knowledge(db_path)
    result = kb2.clean_item("doc-1")
    assert result is None
    
    kb2.put_clean(
        "doc-2",
        kind="doc",
        persona_scope="nebula",
        source_hash="h2",
        topic="Testing",
        content="New content",
        status="ok",
        reason="",
        model="m"
    )
    
    result = kb2.clean_item("doc-2")
    assert result is not None
    assert result["content"] == "New content"
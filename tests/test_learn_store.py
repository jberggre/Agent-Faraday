"""Tests for faraday_ops.learn_store — save, forget, load learned facts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from faraday_ops import memoryfiles
from faraday_ops.compact import estimate_tokens
from faraday_ops.knowledge import Knowledge
from faraday_ops.learn_clean import Fact
from faraday_ops.learn_store import END, START, forget, save


@pytest.fixture()
def kb(tmp_path: Path):
    with Knowledge(tmp_path / "knowledge.db") as knowledge:
        yield knowledge


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    return tmp_path


# -- helpers ----------------------------------------------------------------

def _user_md(home: Path) -> Path:
    """The USER.md the agent actually reads, not a path of the test's own invention."""
    path = Path(memoryfiles.path_for("USER.md", home=home))
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _make_facts(texts, category="rules", sources=("gemini",)):
    return [Fact(text=t, category=category, sources=sources) for t in texts]


# -- test_save_writes_marked_block_and_keeps_handwritten_text ---------------

def test_save_writes_marked_block_and_keeps_handwritten_text(home: Path, kb: Knowledge):
    """Existing USER.md text before and after the block survives byte for byte."""
    user_md = _user_md(home)
    user_md.write_text(
        "# My rules\n\n"
        "## Handwritten section\n\n"
        "Some notes I wrote by hand.\n\n"
        "<!-- learned:start -->\n"
        "<!-- learned:end -->\n"
        "\n"
        "After block text that must survive.\n",
        encoding="utf-8",
    )
    facts = _make_facts(["always back up", "run tests first"], category="rules")
    result = save(facts, home=home, kb=kb)

    body = user_md.read_text(encoding="utf-8")
    assert "Some notes I wrote by hand." in body
    assert "After block text that must survive." in body
    assert "always back up" in body
    assert result["in_user_md"] == 2
    assert result["overflow"] == 0


def test_save_appends_block_when_absent(home: Path, kb: Knowledge):
    """When the markers are absent, save appends the block."""
    user_md = _user_md(home)
    user_md.write_text("Just some text.\n", encoding="utf-8")
    facts = _make_facts(["always back up"], category="rules")
    result = save(facts, home=home, kb=kb)

    body = user_md.read_text(encoding="utf-8")
    assert START in body
    assert END in body
    assert "Just some text." in body
    assert result["in_user_md"] == 1


# -- test_priority_order_fills_the_budget -----------------------------------

def test_priority_order_fills_the_budget(home: Path, kb: Knowledge):
    """Many style facts plus two rules facts under a small limit: rules are in the block, some style overflow."""
    user_md = _user_md(home)
    # Write a USER.md with enough hand-written text that the budget is tight.
    user_md.write_text(
        "<!-- learned:start -->\n"
        "<!-- learned:end -->\n",
        encoding="utf-8",
    )

    # Create many style facts and two rules facts.
    style_facts = _make_facts([f"style fact {i}" for i in range(20)], category="style")
    rule_facts = _make_facts(["rule one", "rule two"], category="rules")
    all_facts = rule_facts + style_facts

    # Use a very small TOKEN_LIMIT override by patching the constant temporarily.
    import faraday_ops.learn_store as ls
    original_limit = ls.TOKEN_LIMIT
    try:
        ls.TOKEN_LIMIT = 50  # force overflow quickly
        result = save(all_facts, home=home, kb=kb)
    finally:
        ls.TOKEN_LIMIT = original_limit

    body = user_md.read_text(encoding="utf-8")
    assert "rule one" in body
    assert "rule two" in body
    assert result["overflow"] > 0


# -- test_facts_also_land_in_the_knowledge_store ----------------------------

def test_facts_also_land_in_the_knowledge_store(home: Path, kb: Knowledge):
    """Search finds one fact with source == 'learn:gemini'."""
    user_md = _user_md(home)
    user_md.write_text(
        "<!-- learned:start -->\n"
        "<!-- learned:end -->\n",
        encoding="utf-8",
    )
    facts = _make_facts(["always back up"], category="rules")
    save(facts, home=home, kb=kb)

    rows = kb.search_documents("back up")
    assert len(rows) >= 1
    sources = {r["source"] for r in rows}
    assert "learn:gemini" in sources


# -- test_forget_removes_only_that_provider ---------------------------------

def test_forget_removes_only_that_provider(home: Path, kb: Knowledge):
    """Fact with sources gemini+copilot survives forget gemini; a gemini-only fact is gone."""
    user_md = _user_md(home)
    sidecar = home / "learned.json"

    # Write initial state.
    facts = [
        Fact(text="gemini only", category="rules", sources=("gemini",)),
        Fact(text="shared fact", category="workflow", sources=("gemini", "copilot")),
    ]
    save(facts, home=home, kb=kb)

    assert sidecar.exists()
    body = user_md.read_text(encoding="utf-8")
    assert "gemini only" in body
    assert "shared fact" in body

    # Forget gemini.
    result = forget("gemini", home=home, kb=kb)

    # Sidecar: gemini-only fact gone, shared survives with sources ("copilot",).
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    texts = {f["text"] for f in data["facts"]}
    assert "gemini only" not in texts
    assert "shared fact" in texts

    # USER.md: gemini-only gone, shared survives.
    body = user_md.read_text(encoding="utf-8")
    assert "gemini only" not in body
    assert "shared fact" in body

    # Store: delete_documents_by_source returns the right count.
    assert result["removed"] >= 1


# -- test_forget_promotes_overflow_facts ------------------------------------

def test_forget_promotes_overflow_facts(home: Path, kb: Knowledge, monkeypatch: pytest.MonkeyPatch):
    """When a high-priority fact is forgotten, a fact that did not fit moves into the block."""
    import faraday_ops.learn_store as ls

    markers = estimate_tokens(START + "\n" + END) + 1
    room_for_one = estimate_tokens("- rule fact") + 1
    monkeypatch.setattr(ls, "TOKEN_LIMIT", markers + room_for_one)

    save(_make_facts(["rule fact"], category="rules", sources=("gemini",)), home=home, kb=kb)
    first = save(_make_facts(["style fact"], category="style", sources=("copilot",)), home=home, kb=kb)
    assert first == {"in_user_md": 1, "overflow": 1}
    assert "style fact" not in _user_md(home).read_text(encoding="utf-8")

    forget("gemini", home=home, kb=kb)

    assert "style fact" in _user_md(home).read_text(encoding="utf-8")


# -- test_saving_twice_does_not_duplicate -----------------------------------

def test_saving_twice_does_not_duplicate(home: Path, kb: Knowledge):
    """Same fact from same provider twice; merges sources by union."""
    sidecar = home / "learned.json"

    facts1 = _make_facts(["always back up"], category="rules", sources=("gemini",))
    save(facts1, home=home, kb=kb)

    facts2 = _make_facts(["always back up"], category="rules", sources=("copilot",))
    save(facts2, home=home, kb=kb)

    data = json.loads(sidecar.read_text(encoding="utf-8"))
    assert len(data["facts"]) == 1
    assert set(data["facts"][0]["sources"]) == {"gemini", "copilot"}


# -- test_knowledge.py: one new test ----------------------------------------

def test_delete_documents_by_source_removes_search_hits(tmp_path: Path):
    """delete_documents_by_source removes the memory_docs and memory_fts rows."""
    with Knowledge(tmp_path / "knowledge.db") as kb:
        kb.add_document("doc-1", "topic", "xyzzy unique content one", source="learn:test")
        kb.add_document("doc-2", "topic", "content two", source="other")

        count = kb.delete_documents_by_source("learn:test")
        assert count == 1

        rows = kb.search_documents("xyzzy unique")
        assert len(rows) == 0

        rows2 = kb.search_documents("content two")
        assert len(rows2) == 1


# -- lessons from delegation: ordinary text passes through ------------------

def test_ordinary_facts_contain_versions_and_paths_unchanged(home: Path, kb: Knowledge):
    """Facts containing 'python 3.12' and 'src/app/main.py' appear unchanged in USER.md."""
    user_md = _user_md(home)
    user_md.write_text(
        "<!-- learned:start -->\n"
        "<!-- learned:end -->\n",
        encoding="utf-8",
    )
    facts = [
        Fact(text="Use python 3.12 for all new scripts", category="rules", sources=("gemini",)),
        Fact(text="Entry point is src/app/main.py", category="workflow", sources=("gemini",)),
    ]
    result = save(facts, home=home, kb=kb)

    body = user_md.read_text(encoding="utf-8")
    assert "python 3.12" in body
    assert "src/app/main.py" in body
    assert result["in_user_md"] == 2
    assert result["overflow"] == 0


def test_the_block_lands_in_the_file_the_agent_reads(home: Path, kb: Knowledge):
    save(_make_facts(["use small commits"]), home=home, kb=kb)
    assert "use small commits" in memoryfiles.read("USER.md", home=home)


def test_the_whole_file_stays_within_the_budget_markers_included(home: Path, kb: Knowledge):
    save(_make_facts([f"rule number {i} " + "word " * 12 for i in range(200)]), home=home, kb=kb)
    raw = _user_md(home).read_text(encoding="utf-8")
    assert estimate_tokens(raw) <= memoryfiles.TOKEN_LIMIT
    assert "[truncated" not in memoryfiles.read("USER.md", home=home)


def test_forgetting_one_source_keeps_the_other_providers_store_entry(home: Path, kb: Knowledge):
    save(_make_facts(["review diffs before merging"], sources=("gemini",)), home=home, kb=kb)
    save(_make_facts(["review diffs before merging"], sources=("copilot",)), home=home, kb=kb)
    forget("gemini", home=home, kb=kb)
    hits = kb.search_documents("diffs", persona="nebula")
    assert [h["source"] for h in hits] == ["learn:copilot"]


def test_equal_priority_facts_keep_review_order(home: Path, kb: Knowledge):
    save(_make_facts(["zebra habit", "apple habit"], category="style"), home=home, kb=kb)
    body = _user_md(home).read_text(encoding="utf-8")
    assert body.index("zebra habit") < body.index("apple habit")

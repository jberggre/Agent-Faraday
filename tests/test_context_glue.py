from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import context_glue, memoryfiles


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))


class _Store:
    def __init__(self, level: str) -> None:
        self.level = level

    def get_preferences(self) -> dict[str, str]:
        return {"experience_level": self.level}


@pytest.mark.parametrize(
    ("level", "phrase"),
    [
        ("never_coded", "without jargon"),
        ("know_a_little", "summarize simply"),
        ("developer", "concise diffs"),
    ],
)
def test_experience_levels_set_the_directive(level: str, phrase: str) -> None:
    out = context_glue.build_owner_context({}, store=_Store(level))
    assert f"Experience level: {level}." in out
    assert phrase in out


def test_default_and_unknown_levels_fall_back() -> None:
    assert "Experience level: know_a_little." in context_glue.build_owner_context({})
    assert "Experience level: know_a_little." in context_glue.build_owner_context(
        {}, store=_Store("expert")
    )


def test_user_and_memory_files_are_injected_and_bounded() -> None:
    for name, body in (("USER.md", "likes tea " * 300), ("MEMORY.md", "ships on friday")):
        target = Path(memoryfiles.path_for(name))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    out = context_glue.build_owner_context({}, max_memory_chars=100)
    assert "USER.md:\nlikes tea" in out
    assert "MEMORY.md:\nships on friday" in out
    assert out.count("likes tea") <= 100 // len("likes tea ") + 1


def test_missing_knowledge_db_is_not_an_error() -> None:
    out = context_glue.build_owner_context({}, query="anything at all")
    assert "Relevant knowledge" not in out
    assert "Experience level" in out


def test_knowledge_hits_are_injected_for_a_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "knowledge.db").write_bytes(b"")
    seen: dict[str, object] = {}

    class FakeKnowledge:
        def __init__(self, path: object, **_kw: object) -> None:
            seen["path"] = Path(str(path))

        def __enter__(self) -> FakeKnowledge:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def search_documents(self, query: str, *, persona: str, limit: int) -> list[dict]:
            seen["limit"] = limit
            return [
                {"topic": "pricing", "snippet": "the [shop] sells mugs"},
                {"topic": "huge", "snippet": "x" * 2000},
            ]

    monkeypatch.setattr("faraday_ops.knowledge.Knowledge", FakeKnowledge)
    out = context_glue.build_owner_context({}, query="shop", max_kb_hits=2)
    assert "Relevant knowledge:\n- pricing: the [shop] sells mugs" in out
    assert "xxxx" not in out
    assert seen["limit"] == 2
    assert seen["path"] == data / "knowledge.db"
    assert "Relevant knowledge" not in context_glue.build_owner_context({}, query="  ")


def test_corrupt_knowledge_db_is_ignored(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "knowledge.db").write_text("not a database", encoding="utf-8")
    out = context_glue.build_owner_context({}, query="shop")
    assert "Relevant knowledge" not in out


def test_ground_truth_directive_and_social_closer_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "knowledge.db").write_bytes(b"")
    called = []

    class SpyKnowledge:
        def __init__(self, *_a: object, **_kw: object) -> None:
            called.append(True)

        def __enter__(self) -> SpyKnowledge:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def search_documents(self, *_a: object, **_kw: object) -> list[dict]:
            return []

    monkeypatch.setattr("faraday_ops.knowledge.Knowledge", SpyKnowledge)
    for ack in ("ok", "Thanks!", "got it", "proceed"):
        out = context_glue.build_owner_context({}, query=ack)
        assert "Authority Hierarchy" in out
        assert "Relevant knowledge" not in out
    assert called == []


def test_seen_ids_dedup_and_rules_and_persona_scope(tmp_path: Path) -> None:
    from faraday_ops.knowledge import Knowledge

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    with Knowledge(data / "knowledge.db", load_vector=False) as kb:
        kb.add_document("doc-sparky", "llama", "llama-swap runs on 8080", persona_scope="sparky")
        kb.add_document("doc-nebula", "llama", "nebula internal llama host", persona_scope="nebula")
        kb.add_rule("operations", "Use llama-swap for llama-server lifecycle")

    seen: set[str] = set()
    first = context_glue.build_owner_context({}, query="llama", persona="sparky", seen_ids=seen)
    assert "[llama]-swap runs on 8080" in first
    assert "nebula internal" not in first
    assert "Relevant system rules:" in first
    assert "doc-sparky" in seen

    second = context_glue.build_owner_context({}, query="llama", persona="sparky", seen_ids=seen)
    assert "Relevant knowledge" not in second
    assert "Relevant system rules" not in second

    nebula_out = context_glue.build_owner_context({}, query="llama", persona="nebula")
    assert "nebula internal" in nebula_out

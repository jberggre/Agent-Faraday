from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import cloud_memory, context_glue, memoryfiles
from faraday_ops.knowledge import Knowledge
from faraday_ops.workbench import runtime


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))


def _cfg() -> dict:
    return {}


def _write_mem(name: str, text: str) -> None:
    p = Path(memoryfiles.path_for(name))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _setup_kb(tmp_path: Path) -> tuple[dict, Path]:
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    cfg = _cfg()
    db = data / "knowledge.db"
    _write_mem("USER.md", "owner likes tea")
    _write_mem("MEMORY.md", "project uses sqlite")
    with Knowledge(db, load_vector=False) as kb:
        kb.add_document("doc-1", "pricing", "the shop sells mugs", persona_scope="sparky")
        kb.add_rule("operations", "Use llama-swap for lifecycle")
        # clean copies
        kb.put_clean(
            "doc-1",
            kind="doc",
            persona_scope="sparky",
            source_hash=cloud_memory.source_hash("pricing", "the shop sells mugs"),
            topic="pricing",
            content="the shop sells items",
            status="ok",
            reason="",
            model="m",
        )
        kb.put_clean(
            "rule:1",
            kind="rule",
            persona_scope="both",
            source_hash=cloud_memory.source_hash("operations", "Use llama-swap for lifecycle"),
            topic="operations",
            content="Use a local process manager",
            status="ok",
            reason="",
            model="m",
        )
        for name in ("USER.md", "MEMORY.md"):
            content = memoryfiles.read(name)
            kb.put_clean(
                f"file:{name}",
                kind="file",
                persona_scope="both",
                source_hash=cloud_memory.source_hash(name, content),
                topic=name,
                content=f"clean {name}",
                status="ok",
                reason="",
                model="m",
            )
    return cfg, db


def test_memory_files_for_full_returns_originals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, _ = _setup_kb(tmp_path)
    monkeypatch.setattr(cloud_memory, "machine_trust", lambda cfg: "full")
    out = cloud_memory.memory_files_for(cfg, private=False)
    assert out is not None
    assert "owner likes tea" in out
    assert "project uses sqlite" in out


def test_memory_files_for_cleaned_uses_clean_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, _ = _setup_kb(tmp_path)
    monkeypatch.setattr(cloud_memory, "machine_trust", lambda cfg: "cleaned")
    out = cloud_memory.memory_files_for(cfg, private=False)
    assert out is not None
    assert "clean USER.md" in out
    assert "clean MEMORY.md" in out
    assert "owner likes tea" not in out


def test_memory_files_for_cleaned_stale_or_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, db = _setup_kb(tmp_path)
    monkeypatch.setattr(cloud_memory, "machine_trust", lambda cfg: "cleaned")
    # make stale by changing file
    _write_mem("USER.md", "owner likes coffee now")
    # remove MEMORY clean row
    with Knowledge(db, load_vector=False) as kb:
        kb.conn.execute("DELETE FROM memory_clean WHERE item_id = ?", ("file:MEMORY.md",))
        kb.conn.commit()
    out = cloud_memory.memory_files_for(cfg, private=False)
    assert out is not None
    assert "# USER.md\n(not cleaned yet)" in out
    assert "# MEMORY.md\n(not cleaned yet)" in out


def test_memory_files_for_none_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, _ = _setup_kb(tmp_path)
    monkeypatch.setattr(cloud_memory, "machine_trust", lambda cfg: "none")
    assert cloud_memory.memory_files_for(cfg, private=False) is None


def test_memory_files_for_private_returns_originals_even_if_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, _ = _setup_kb(tmp_path)
    monkeypatch.setattr(cloud_memory, "machine_trust", lambda cfg: "none")
    out = cloud_memory.memory_files_for(cfg, private=True)
    assert out is not None
    assert "owner likes tea" in out


def test_cleaned_hits_returns_clean_docs_and_rules(tmp_path: Path) -> None:
    cfg, _ = _setup_kb(tmp_path)
    docs, rules = cloud_memory.cleaned_hits(cfg, "shop sells", 5, persona="sparky")
    assert "Relevant knowledge:" in docs
    assert "the shop sells items" in docs
    assert "mugs" not in docs
    docs2, rules2 = cloud_memory.cleaned_hits(cfg, "local process manager", 5, persona="sparky")
    assert "Relevant system rules:" in rules2
    assert "Use a local process manager" in rules2


def test_cleaned_hits_skips_stale_hash_and_missing_source(tmp_path: Path) -> None:
    cfg, db = _setup_kb(tmp_path)
    # make doc stale
    with Knowledge(db, load_vector=False) as kb:
        kb.add_document("doc-1", "pricing", "the shop sells mugs v2", persona_scope="sparky")
        # drop rule source
        kb.conn.execute("DELETE FROM system_rules WHERE rule_id = 1")
        kb.conn.commit()
    docs, rules = cloud_memory.cleaned_hits(cfg, "sells lifecycle", 5, persona="sparky")
    assert docs == ""
    assert rules == ""


def test_cleaned_hits_missing_table_or_db_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg()
    docs, rules = cloud_memory.cleaned_hits(cfg, "anything", 5)
    assert (docs, rules) == ("", "")
    # simulate error
    monkeypatch.setattr("faraday_ops.cloud_memory.config_mod.data_dir", lambda cfg: (_ for _ in ()).throw(RuntimeError("boom")))
    docs, rules = cloud_memory.cleaned_hits(cfg, "anything", 5)
    assert (docs, rules) == ("", "")


def test_build_owner_context_trust_levels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, _ = _setup_kb(tmp_path)
    # full
    out = context_glue.build_owner_context(cfg, query="shop", trust="full")
    assert "owner likes tea" in out
    assert "mugs" in out
    # cleaned
    out = context_glue.build_owner_context(cfg, query="shop", trust="cleaned")
    assert "owner likes tea" not in out
    assert "clean USER.md" in out
    assert "the shop sells items" in out
    assert "mugs" not in out
    # none
    out = context_glue.build_owner_context(cfg, query="shop", trust="none")
    assert "owner likes tea" not in out
    assert "clean USER.md" not in out
    assert "Relevant knowledge" not in out
    assert context_glue.GROUND_TRUTH_DIRECTIVE in out


def test_build_owner_context_hosted_true_forces_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, _ = _setup_kb(tmp_path)
    monkeypatch.setattr(cloud_memory, "machine_trust", lambda cfg: "full")
    out = context_glue.build_owner_context(cfg, query="sells", hosted=True)
    assert "owner likes tea" not in out
    assert "Relevant knowledge" not in out


def test_build_owner_context_default_uses_machine_trust(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, _ = _setup_kb(tmp_path)
    monkeypatch.setattr(cloud_memory, "machine_trust", lambda cfg: "cleaned")
    out = context_glue.build_owner_context(cfg, query="sells")
    assert "clean USER.md" in out
    assert "owner likes tea" not in out


def test_private_full_run_keeps_memory_when_a_seat_is_cleaned(tmp_path: Path) -> None:
    cfg, _ = _setup_kb(tmp_path)
    cfg["seats"] = {"chat_providers": {"x": {"allow_hosted": True, "memory_trust": "cleaned"}}}
    out = context_glue.build_owner_context(cfg, query="shop", trust="full")
    assert "owner likes tea" in out


def test_context_glue_machine_trust_preserves_cleaned_level(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = {"seats": {"chat_providers": {"x": {"allow_hosted": True, "memory_trust": "cleaned"}}}}
    assert context_glue.machine_trust(cfg) == "cleaned"
    # A monkeypatched hosted_reachable still forces full down to none (fail closed).
    monkeypatch.setattr(context_glue, "hosted_reachable", lambda _cfg: True)
    assert context_glue.machine_trust({"workbench": {"runtime": {"provider": "ollama"}}}) == "none"


def test_cloud_memory_and_refresh_import_first() -> None:
    import subprocess
    import sys
    repo_root = Path(__file__).resolve().parents[1]
    for name in ("faraday_ops.cloud_memory", "faraday_ops.refresh"):
        result = subprocess.run(
            [sys.executable, "-c", f"import {name}"],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"import {name} failed:\n{result.stderr}"


def test_runtime_user_profile_context_passes_trust(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def fake_build(cfg, *, store=None, query="", max_memory_chars=1200, max_kb_hits=3, persona=None, seen_ids=None, max_bm25=None, include_rules=True, hosted=False, trust=None):
        seen["trust"] = trust
        seen["hosted"] = hosted
        seen["query"] = query
        return "ok"

    monkeypatch.setattr(context_glue, "build_owner_context", fake_build)
    monkeypatch.setattr(context_glue, "run_trust", lambda cfg, chat_spec, private=False: "cleaned")
    out = runtime._user_profile_context(store=None, cfg={"x": 1}, query="hello", trust="cleaned")
    assert out == "ok"
    assert seen["trust"] == "cleaned"
    assert seen["query"] == "hello"

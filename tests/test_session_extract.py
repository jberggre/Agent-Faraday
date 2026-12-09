"""Hermetic tests for faraday_ops.session_extract."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from faraday_ops import session_extract
from faraday_ops.knowledge import Knowledge
from faraday_ops.workbench.store import WorkbenchStore


def test_trivial_sessions_are_skipped_without_calling_model() -> None:
    called = []
    facts = session_extract.extract_facts(
        {},
        [{"role": "user", "content": "thanks!"}, {"role": "assistant", "content": "You are welcome, let me know if you need anything else today!"}],
        client=lambda m, p: called.append((m, p)) or "{}",
    )
    assert facts == []
    assert called == []


def test_extract_and_persist_completed_sessions_is_idempotent(tmp_path: Path) -> None:
    wb_path = tmp_path / "workbench.db"
    kb_path = tmp_path / "knowledge.db"

    store = WorkbenchStore(wb_path)
    store.migrate()
    with sqlite3.connect(wb_path) as conn:
        conn.execute(
            "INSERT INTO runs (id, session_id, workspace, agent, mode, perms, status, prompt, created_at, updated_at) "
            "VALUES ('run-1', 'sess-1', '/tmp/w', 'builder', 'build', 'smart', 'succeeded', "
            "'Switch builder to llama_cpp with ncmoe 18 and keep embeddings on Ollama.', "
            "'2026-12-08T00:00:00Z', '2026-12-08T00:05:00Z')"
        )
        conn.execute(
            "INSERT INTO run_events (run_id, seq, kind, data, created_at) "
            "VALUES ('run-1', 1, 'run.done', ?, '2026-12-08T00:05:00Z')",
            (json.dumps({"text": "Updated config/config.yaml to run builder on llama_cpp at 77.6 tok/s while keeping nomic-embed-text on Ollama."}),),
        )
        conn.commit()

    payload = json.dumps(
        {
            "facts": [
                {
                    "topic": "builder-backend",
                    "content": "Builder runs qwen4:35b-a3b on llama_cpp (-ncmoe 18) while embeddings stay on Ollama.",
                    "kind": "decision",
                    "entity": "builder-llama-cpp",
                },
                {
                    "topic": "ci-workflow",
                    "content": "CI checks ruff EXE001 across scripts.",
                    "kind": "decision",
                    "entity": ".github/workflows/ci.yml",
                },
            ]
        }
    )
    calls: list[str] = []

    def fake_client(model: str, prompt: str) -> str:
        calls.append(model)
        return payload

    res1 = session_extract.extract_completed_sessions(
        {}, workbench_db=wb_path, knowledge_db=kb_path, client=fake_client
    )
    assert res1["processed"] == 1
    assert res1["written"] == 2
    assert len(calls) == 1

    # Second run skips already-extracted run-1 without calling the model
    res2 = session_extract.extract_completed_sessions(
        {}, workbench_db=wb_path, knowledge_db=kb_path, client=fake_client
    )
    assert res2["processed"] == 0
    assert res2["written"] == 0
    assert len(calls) == 1

    with Knowledge(kb_path, load_vector=False) as kb:
        docs = kb.search_documents("llama_cpp", persona="nebula", limit=5)
        assert len(docs) == 1
        ent = kb.get_entity("decision:builder-llama-cpp")
        assert ent is not None and ent["label"] == "builder-backend"
        ci_ent = kb.get_entity("decision:github-workflows-ci.yml")
        assert ci_ent is not None and ci_ent["label"] == "ci-workflow"


def test_default_workbench_db_path_uses_state_dir_and_embeddings_degrade_gracefully(
    tmp_path: Path, monkeypatch
) -> None:
    from faraday_ops import embed as embed_mod, paths

    home = tmp_path / "fhome"
    data = tmp_path / "data"
    monkeypatch.setenv("FARADAY_HOME", str(home))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))

    wb_path = paths.workbench_db()
    kb_path = data / "knowledge.db"
    store = WorkbenchStore(wb_path)
    store.migrate()
    with sqlite3.connect(wb_path) as conn:
        conn.execute(
            "INSERT INTO runs (id, session_id, workspace, agent, mode, perms, status, prompt, created_at, updated_at) "
            "VALUES ('run-v1', 'sess-v1', '/tmp/w', 'builder', 'build', 'smart', 'succeeded', "
            "'Switch architect to deepseek-r1:14b at 32k context on llama-swap.', "
            "'2026-12-08T01:00:00Z', '2026-12-08T01:05:00Z')"
        )
        conn.execute(
            "INSERT INTO run_events (run_id, seq, kind, data, created_at) "
            "VALUES ('run-v1', 1, 'run.done', ?, '2026-12-08T01:05:00Z')",
            (json.dumps({"text": "Updated architect to 32k q8_0 KV on llama-swap at 64.0 tok/s."}),),
        )
        conn.commit()

    payload = json.dumps(
        {
            "facts": [
                {
                    "topic": "architect-32k",
                    "content": "Architect runs deepseek-r1:14b at 32k context with q8_0 KV on llama-swap.",
                    "kind": "decision",
                    "entity": "architect-32k",
                }
            ]
        }
    )

    vec_a = [0.0] * 768
    vec_a[0] = 1.0
    monkeypatch.setattr(embed_mod, "embed", lambda text, **kw: list(vec_a))
    res = session_extract.extract_completed_sessions(
        {"storage": {"embedding_model": "nomic-embed-text"}},
        workbench_db=None,
        knowledge_db=kb_path,
        client=lambda m, p: payload,
        use_embeddings=True,
    )
    assert res["processed"] == 1
    assert res["written"] == 1
    with Knowledge(kb_path, load_vector=True) as kb:
        # Probe whether the vector extension loads on this machine the same way
        # the code does; CI may lack sqlite_vec, which is a normal reported result.
        probe = Knowledge(tmp_path / "probe.db", load_vector=True)
        vectors_available = probe.vector_enabled
        probe.close()

        if vectors_available:
            assert kb.vector_enabled is True
            hits = kb.similar_documents(vec_a, persona="nebula", limit=5)
            assert len(hits) == 1 and hits[0]["topic"] == "architect-32k"
        else:
            assert kb.vector_enabled is False

    # When the embedder fails on a second run, extraction still succeeds FTS-only.
    with sqlite3.connect(wb_path) as conn:
        conn.execute(
            "INSERT INTO runs (id, session_id, workspace, agent, mode, perms, status, prompt, created_at, updated_at) "
            "VALUES ('run-v2', 'sess-v2', '/tmp/w', 'builder', 'build', 'smart', 'succeeded', "
            "'Document why gemma4:26b-a4b vision remains on Ollama instead of llama-swap.', "
            "'2026-12-08T02:00:00Z', '2026-12-08T02:05:00Z')"
        )
        conn.execute(
            "INSERT INTO run_events (run_id, seq, kind, data, created_at) "
            "VALUES ('run-v2', 1, 'run.done', ?, '2026-12-08T02:05:00Z')",
            (json.dumps({"text": "Measured Ollama 116.9 tok/s vs DFlash 90.9 tok/s so vision stays on Ollama."}),),
        )
        conn.commit()

    def broken_embed(text: str, **kw: object) -> list[float]:
        raise embed_mod.EmbedError("ollama down")

    monkeypatch.setattr(embed_mod, "embed", broken_embed)
    payload2 = json.dumps(
        {
            "facts": [
                {
                    "topic": "vision-ollama",
                    "content": "Vision role stays on Ollama because draft speculative decoding hits 116.9 tok/s.",
                    "kind": "fact",
                    "entity": "vision-ollama",
                }
            ]
        }
    )
    res2 = session_extract.extract_completed_sessions(
        {},
        workbench_db=None,
        knowledge_db=kb_path,
        client=lambda m, p: payload2,
        use_embeddings=True,
    )
    assert res2["processed"] == 1 and res2["written"] == 1
    with Knowledge(kb_path, load_vector=False) as kb:
        assert len(kb.search_documents("Ollama 116.9", persona="nebula", limit=5)) == 1


def _seed_runs(wb_path: Path, count: int) -> list[str]:
    store = WorkbenchStore(wb_path)
    store.migrate()
    ids = [f"run-{i:02d}" for i in range(1, count + 1)]
    with sqlite3.connect(wb_path) as conn:
        for i, run_id in enumerate(ids, start=1):
            stamp = f"2026-12-08T00:{i:02d}:00Z"
            conn.execute(
                "INSERT INTO runs (id, session_id, workspace, agent, mode, perms, status, prompt, created_at, updated_at) "
                "VALUES (?, ?, '/tmp/w', 'builder', 'build', 'smart', 'succeeded', ?, ?, ?)",
                (run_id, f"sess-{i}", f"Switch builder {i} to llama_cpp with ncmoe 18 and keep embeddings on Ollama.",
                 stamp, stamp),
            )
            conn.execute(
                "INSERT INTO run_events (run_id, seq, kind, data, created_at) VALUES (?, 1, 'run.done', ?, ?)",
                (run_id, json.dumps({"text": f"Updated config {i} so the builder runs on llama_cpp at 77.6 tok/s."}), stamp),
            )
        conn.commit()
    return ids


def _fact(n: int) -> str:
    return json.dumps({"facts": [{"topic": f"fact-{n}", "content": f"Durable fact number {n} about the builder.",
                                  "kind": "decision", "entity": f"entity-{n}"}]})


def _extracted(kb_path: Path) -> dict[str, int]:
    with Knowledge(kb_path, load_vector=False) as kb:
        rows = kb.conn.execute("SELECT run_id, facts_written FROM extracted_sessions").fetchall()
    return {str(r["run_id"]): int(r["facts_written"]) for r in rows}


def test_an_unreadable_reply_is_tried_again_next_time(tmp_path: Path) -> None:
    wb_path, kb_path = tmp_path / "workbench.db", tmp_path / "knowledge.db"
    _seed_runs(wb_path, 1)
    replies = iter(['{"facts": [{"topic": "cut off', _fact(1)])

    first = session_extract.extract_completed_sessions(
        {}, workbench_db=wb_path, knowledge_db=kb_path, client=lambda m, p: next(replies))
    second = session_extract.extract_completed_sessions(
        {}, workbench_db=wb_path, knowledge_db=kb_path, client=lambda m, p: next(replies))

    assert first["written"] == 0
    assert second["written"] == 1
    assert _extracted(kb_path) == {"run-01": 1}


def test_a_run_that_never_gives_a_readable_reply_is_given_up_after_three_tries(tmp_path: Path) -> None:
    wb_path, kb_path = tmp_path / "workbench.db", tmp_path / "knowledge.db"
    _seed_runs(wb_path, 1)
    calls: list[str] = []

    def garbled(model: str, prompt: str) -> str:
        calls.append(model)
        return "not json at all"

    for _ in range(4):
        session_extract.extract_completed_sessions({}, workbench_db=wb_path, knowledge_db=kb_path, client=garbled)

    assert len(calls) == 3
    assert _extracted(kb_path) == {"run-01": 0}


def test_older_runs_are_reached_once_newer_ones_are_done(tmp_path: Path) -> None:
    wb_path, kb_path = tmp_path / "workbench.db", tmp_path / "knowledge.db"
    ids = _seed_runs(wb_path, 25)
    counter = iter(range(1, 100))

    for _ in range(5):
        session_extract.extract_completed_sessions(
            {}, workbench_db=wb_path, knowledge_db=kb_path, max_sessions=5,
            client=lambda m, p: _fact(next(counter)))

    assert sorted(_extracted(kb_path)) == ids


def test_one_run_that_cannot_be_stored_does_not_stop_the_batch(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops.knowledge import KnowledgeError

    wb_path, kb_path = tmp_path / "workbench.db", tmp_path / "knowledge.db"
    _seed_runs(wb_path, 2)
    real_persist = session_extract.persist_facts
    seen: list[str] = []

    def persist_once_broken(kb, facts, *, session_id, **kw):
        seen.append(session_id)
        if len(seen) == 1:
            raise KnowledgeError("embedding has 384 dimensions, expected 768")
        return real_persist(kb, facts, session_id=session_id, **kw)

    monkeypatch.setattr(session_extract, "persist_facts", persist_once_broken)
    counter = iter(range(1, 100))

    result = session_extract.extract_completed_sessions(
        {}, workbench_db=wb_path, knowledge_db=kb_path, client=lambda m, p: _fact(next(counter)))

    assert result["written"] == 1
    assert len(_extracted(kb_path)) == 1

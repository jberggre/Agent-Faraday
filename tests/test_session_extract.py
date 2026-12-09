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

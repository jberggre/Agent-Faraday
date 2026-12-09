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
                }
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
    assert res1["written"] == 1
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

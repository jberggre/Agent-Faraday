"""Cleaning owner memory before a hosted model may see it.

Every test uses a database under `tmp_path` and a fake client, so no real model
is contacted and no memory file on the machine leaks into the run.
"""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import pytest

from faraday_ops import cloud_memory, memoryfiles, offload, session_extract
from faraday_ops.knowledge import Knowledge


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(
        offload, "sensitive_values", lambda cfg, prompt="", env=None: []
    )
    monkeypatch.setattr(memoryfiles, "read", lambda name, **kwargs: "")


def test_pattern_hits_finds_each_shape():
    text = (
        "contact jane@example.com or +1 (555) 123-4567 from "
        + "/home/" + "alice/notes.txt on 10.0.0.7 with api_key = \"abcd1234efgh\" "
        + "chat_" + "id: " + "99887766"
    )
    assert cloud_memory.pattern_hits(text, {}) == [
        "email",
        "phone",
        "home-path",
        "ip",
        "secret",
        "chat-id",
    ]


def test_pattern_hits_clean_text():
    text = "Use pathlib for paths in version 3.12.4 and prefer small commits."
    assert cloud_memory.pattern_hits(text, {}) == []


def test_pattern_hits_sensitive_values(monkeypatch):
    monkeypatch.setattr(
        offload,
        "sensitive_values",
        lambda cfg, prompt="", env=None: ["super-secret-value"],
    )
    assert cloud_memory.pattern_hits("here is super-secret-value in text", {}) == [
        "sensitive-value"
    ]

    def boom(cfg, prompt="", env=None):
        raise RuntimeError("no secrets available")

    monkeypatch.setattr(offload, "sensitive_values", boom)
    assert cloud_memory.pattern_hits("plain text", {}) == []


def test_clean_text_returns_model_output():
    seen: dict[str, str] = {}

    def client(model, prompt):
        seen["model"] = model
        seen["prompt"] = prompt
        return "Use pathlib.Path for every path."

    cleaned, reason = cloud_memory.clean_text({}, "raw text", client=client)
    assert cleaned == "Use pathlib.Path for every path."
    assert reason == ""
    assert seen["prompt"] == cloud_memory.CLEAN_PROMPT + "raw text"
    assert seen["model"] == session_extract.DEFAULT_MODEL


def test_clean_text_drops_when_pattern_remains():
    def client(model, prompt):
        return "email jane@example.com"

    cleaned, reason = cloud_memory.clean_text({}, "raw text", client=client)
    assert cleaned is None
    assert reason == "pattern: email"


def test_clean_text_drops_empty_output():
    def client(model, prompt):
        return "   \n\t "

    cleaned, reason = cloud_memory.clean_text({}, "raw text", client=client)
    assert cleaned is None
    assert reason == "empty"


def test_clean_text_refuses_a_remote_cleaner(monkeypatch):
    cfg = {"models": {"local_ollama_host": "http://example.com:11434"}}

    def fail(*args, **kwargs):
        raise AssertionError("a remote host must not be called")

    monkeypatch.setattr(session_extract, "_ollama_generate", fail)
    cleaned, reason = cloud_memory.clean_text(cfg, "raw text")
    assert cleaned is None
    assert reason == "cleaning model is not local"


def test_clean_text_asks_for_plain_text(monkeypatch):
    """clean_text must ask Ollama for plain text, not JSON, and allow a long reply."""
    captured_body: dict = {}

    def fake_urlopen(req, timeout=None):
        captured_body.update(json.loads(req.data.decode("utf-8")))
        # Return a response whose JSON is {"response": "A clean note."}
        import io
        resp_bytes = json.dumps({"response": "A clean note."}).encode("utf-8")
        return io.BytesIO(resp_bytes)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(session_extract.gpu_mod, "prepare_provider_vram", lambda cfg, provider: None)

    cleaned, reason = cloud_memory.clean_text({}, "A note.")
    assert cleaned == "A clean note."
    assert reason == ""
    assert "format" not in captured_body, "clean_text must not ask for JSON format"
    assert captured_body["options"]["num_predict"] >= 4096


def test_short_sensitive_values_are_ignored(monkeypatch):
    """pattern_hits must ignore sensitive values shorter than 8 characters."""
    monkeypatch.setattr(
        offload,
        "sensitive_values",
        lambda cfg, prompt="", env=None: ["1", "true", "s3cr3t-value-long"],
    )
    # "1" and "true" are too short and should be ignored; "s3cr3t-value-long" is long enough.
    assert "sensitive-value" not in cloud_memory.pattern_hits("step 1 is true", {})
    assert "sensitive-value" in cloud_memory.pattern_hits("uses s3cr3t-value-long here", {})


def test_refresh_cleans_new_and_changed_items(tmp_path: Path):
    db_path = tmp_path / "knowledge.db"
    with Knowledge(db_path) as kb:
        kb.add_document("doc-1", "infra", "Use the fast tier first.")
        kb.add_document("doc-2", "style", "Prefer pathlib over os.path.")
        kb.add_rule("python_style", "Quote every path variable in shell scripts")

    def client(model, prompt):
        return "Clean text."

    first = cloud_memory.refresh({}, db_path, client=client)
    assert first["cleaned"] == 3
    assert first["dropped"] == 0
    assert first["error"] == ""
    with Knowledge(db_path) as kb:
        assert kb.clean_counts().get("ok", 0) == 3

    second = cloud_memory.refresh({}, db_path, client=client)
    assert second["cleaned"] == 0

    with Knowledge(db_path) as kb:
        kb.add_document("doc-3", "new", "Brand new note.")

    third = cloud_memory.refresh({}, db_path, client=client)
    assert third["cleaned"] == 1


def test_refresh_respects_limit(tmp_path: Path):
    db_path = tmp_path / "knowledge.db"
    with Knowledge(db_path) as kb:
        kb.add_document("doc-1", "a", "First note.")
        kb.add_document("doc-2", "b", "Second note.")
        kb.add_document("doc-3", "c", "Third note.")

    result = cloud_memory.refresh(
        {}, db_path, client=lambda model, prompt: "Clean text.", limit=2
    )
    assert result["cleaned"] == 2
    assert result["remaining"] == 1


def test_refresh_stores_drops(tmp_path: Path):
    db_path = tmp_path / "knowledge.db"
    with Knowledge(db_path) as kb:
        kb.add_document("doc-1", "infra", "Contact jane@example.com")
        kb.add_document("doc-2", "style", "Email bob@example.com")
        kb.add_rule("python_style", "Email jane@example.com in notes")

    def client(model, prompt):
        return "Contact jane@example.com"

    result = cloud_memory.refresh({}, db_path, client=client)
    assert result["cleaned"] == 0
    assert result["dropped"] == 3
    with Knowledge(db_path) as kb:
        assert kb.clean_counts().get("dropped", 0) == 3


def test_dropped_items_keep_no_text(tmp_path: Path):
    db_path = tmp_path / "knowledge.db"
    with Knowledge(db_path) as kb:
        kb.add_document("doc-1", "infra", "Contact jane@example.com")
        kb.add_document("doc-2", "style", "Email bob@example.com")
        kb.add_rule("python_style", "Email jane@example.com in notes")

    def client(model, prompt):
        return "Contact jane@example.com"

    result = cloud_memory.refresh({}, db_path, client=client)
    assert result["cleaned"] == 0
    assert result["dropped"] == 3
    with Knowledge(db_path) as kb:
        rows = kb.conn.execute("SELECT content FROM memory_clean WHERE status = 'dropped'").fetchall()
        assert len(rows) == 3
        for row in rows:
            assert row[0] == ""


def test_refresh_stops_when_model_unavailable(tmp_path: Path):
    db_path = tmp_path / "knowledge.db"
    with Knowledge(db_path) as kb:
        kb.add_document("doc-1", "a", "First note.")
        kb.add_document("doc-2", "b", "Second note.")

    def client(model, prompt):
        raise OSError("model offline")

    result = cloud_memory.refresh({}, db_path, client=client)
    assert result["error"]
    assert result["cleaned"] == 0
    assert result["dropped"] == 0
    with Knowledge(db_path) as kb:
        assert kb.clean_counts() == {}


def test_refresh_includes_memory_files(tmp_path: Path, monkeypatch):
    def fake_read(name, **kwargs):
        return {
            "MEMORY.md": "Owner prefers dark mode.",
            "USER.md": "Owner is James.",
        }.get(name, "")

    monkeypatch.setattr(memoryfiles, "read", fake_read)
    db_path = tmp_path / "knowledge.db"
    with Knowledge(db_path):
        pass

    result = cloud_memory.refresh(
        {}, db_path, client=lambda model, prompt: "Clean text."
    )
    assert result["cleaned"] == 2
    with Knowledge(db_path) as kb:
        memory = kb.clean_item("file:MEMORY.md")
        user = kb.clean_item("file:USER.md")
    assert memory is not None
    assert memory["kind"] == "file"
    assert memory["persona_scope"] == "both"
    assert memory["topic"] == "MEMORY.md"
    assert user is not None

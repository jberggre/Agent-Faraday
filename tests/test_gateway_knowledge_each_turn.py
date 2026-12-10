"""Knowledge documents must appear on every turn, not just the first."""
from __future__ import annotations

from pathlib import Path

from faraday_ops import knowledge as knowledge_mod


def test_a_document_is_shown_again_when_asked_again(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops import gateway

    data_dir = tmp_path / "data"
    faraday_home = tmp_path / "fhome"
    data_dir.mkdir(parents=True)
    faraday_home.mkdir(parents=True)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FARADAY_HOME", str(faraday_home))

    with knowledge_mod.Knowledge(data_dir / "knowledge.db") as kb:
        kb.add_document(
            "doc-nebula-1",
            "llama-swap setup",
            "llama-swap serves qwen4 on port 8080 cleanly.",
            persona_scope="nebula",
            source="note",
        )

    cfg = {
        "data_dir": str(data_dir),
        "memory": {"persona": "nebula"},
        "daemon": {"telegram": {"owner_ids": [7]}},
        "offload": {"secrets_file": str(tmp_path / "no-secrets.env")},
        "gateway": {"facts": False},
    }

    prompts: list[str] = []

    def fake_ask(_cfg: dict, prompt: str) -> dict:
        prompts.append(prompt)
        return {"ok": True, "text": "ok", "model": "fake", "reason": "", "agent": "dispatcher"}

    def fake_send(chat_id: int, text: str) -> None:
        pass

    fake_send.delivers = True  # type: ignore[attr-defined]

    upd1 = {
        "update_id": 1,
        "message": {"message_id": 1, "from": {"id": 7, "is_bot": False}, "chat": {"id": 7, "type": "private"}, "text": "Tell me about llama-swap"},
    }
    upd2 = {
        "update_id": 2,
        "message": {"message_id": 2, "from": {"id": 7, "is_bot": False}, "chat": {"id": 7, "type": "private"}, "text": "Remind me about llama-swap again"},
    }
    upd3 = {
        "update_id": 3,
        "message": {"message_id": 3, "from": {"id": 7, "is_bot": False}, "chat": {"id": 7, "type": "private"}, "text": "What was that llama-swap thing?"},
    }

    gateway.handle_update(cfg, upd1, send=fake_send, ask=fake_ask)
    gateway.handle_update(cfg, upd2, send=fake_send, ask=fake_ask)
    gateway.handle_update(cfg, upd3, send=fake_send, ask=fake_ask)

    assert len(prompts) == 3
    for i, prompt in enumerate(prompts):
        assert "llama-swap setup" in prompt, f"prompt {i} missing the document title"


def test_an_old_seen_list_in_a_saved_session_is_ignored(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops import gateway

    data_dir = tmp_path / "data"
    faraday_home = tmp_path / "fhome"
    data_dir.mkdir(parents=True)
    faraday_home.mkdir(parents=True)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FARADAY_HOME", str(faraday_home))

    with knowledge_mod.Knowledge(data_dir / "knowledge.db") as kb:
        kb.add_document(
            "doc-nebula-1",
            "llama-swap setup",
            "llama-swap serves qwen4 on port 8080 cleanly.",
            persona_scope="nebula",
            source="note",
        )

    cfg = {
        "data_dir": str(data_dir),
        "memory": {"persona": "nebula"},
        "daemon": {"telegram": {"owner_ids": [7]}},
        "offload": {"secrets_file": str(tmp_path / "no-secrets.env")},
        "gateway": {"facts": False},
    }

    # Pre-seed the session with a stale seen_kb_ids list.
    session_path = gateway.session_path(cfg, 7)
    session_path.parent.mkdir(parents=True, exist_ok=True)
    import json
    session_path.write_text(json.dumps({
        "chat_id": 7,
        "agent": gateway.AGENT,
        "task": gateway.TASK,
        "created_at": None,
        "updated_at": None,
        "messages": [],
        "seen_kb_ids": ["doc-nebula-1"],
    }), encoding="utf-8")

    prompts: list[str] = []

    def fake_ask(_cfg: dict, prompt: str) -> dict:
        prompts.append(prompt)
        return {"ok": True, "text": "ok", "model": "fake", "reason": "", "agent": "dispatcher"}

    def fake_send(chat_id: int, text: str) -> None:
        pass

    fake_send.delivers = True  # type: ignore[attr-defined]

    upd = {
        "update_id": 1,
        "message": {"message_id": 1, "from": {"id": 7, "is_bot": False}, "chat": {"id": 7, "type": "private"}, "text": "Tell me about llama-swap"},
    }

    gateway.handle_update(cfg, upd, send=fake_send, ask=fake_ask)

    assert len(prompts) == 1
    assert "llama-swap setup" in prompts[0]
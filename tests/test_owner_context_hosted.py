from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import context_glue, gateway
from faraday_ops.workbench import runtime


SECRET_MEMORY = "SECRET-MEMORY-LINE"
SECRET_KB = "SECRET-KB-LINE"


@pytest.fixture()
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("FARADAY_TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("FARADAY_TELEGRAM_OWNER_IDS", raising=False)
    monkeypatch.delenv("FARADAY_TELEGRAM_OWNER_ID", raising=False)
    return {
        "daemon": {"telegram": {"owner_ids": [7]}},
        "offload": {"secrets_file": str(tmp_path / "no-secrets.env")},
        "gateway": {"facts": False},
    }


def _patch_secrets(monkeypatch):
    def fake_read(name, *, max_chars=8000):
        return SECRET_MEMORY

    def fake_hits(cfg, query, limit, **kwargs):
        return ("Relevant knowledge:\n- " + SECRET_KB, "")

    monkeypatch.setattr("faraday_ops.memoryfiles.read", fake_read)
    monkeypatch.setattr("faraday_ops.context_glue._knowledge_hits", fake_hits)


def test_hosted_context_leaves_out_memory_and_knowledge(monkeypatch):
    _patch_secrets(monkeypatch)
    out = context_glue.build_owner_context({}, query="what do I like", hosted=True)
    assert SECRET_MEMORY not in out
    assert SECRET_KB not in out
    assert context_glue.GROUND_TRUTH_DIRECTIVE in out


def test_local_context_keeps_memory_and_knowledge(monkeypatch):
    _patch_secrets(monkeypatch)
    out = context_glue.build_owner_context({}, query="what do I like", hosted=False)
    assert SECRET_MEMORY in out
    assert SECRET_KB in out


def test_hosted_reachable_false_for_local_only_config():
    assert (
        context_glue.hosted_reachable({"workbench": {"runtime": {"provider": "ollama"}}})
        is False
    )


def test_hosted_reachable_true_when_allow_hosted_is_set_anywhere():
    assert (
        context_glue.hosted_reachable(
            {
                "seats": {
                    "chat_providers": {
                        "x": {
                            "provider": "openai",
                            "base_url": "https://api.example.com/v1",
                            "allow_hosted": True,
                        }
                    }
                }
            }
        )
        is True
    )
    assert context_glue.hosted_reachable({"workbench": {"runtime": {"allow_hosted": True}}}) is True


def test_hosted_reachable_true_when_default_provider_is_hosted():
    assert context_glue.hosted_reachable({"workbench": {"runtime": {"provider": "anthropic"}}}) is True


def test_workbench_profile_context_respects_hosted(monkeypatch):
    _patch_secrets(monkeypatch)
    out = runtime._user_profile_context(None, {}, "q", hosted=True)
    assert SECRET_MEMORY not in out
    assert SECRET_KB not in out
    out = runtime._user_profile_context(None, {}, "q", hosted=False)
    assert SECRET_MEMORY in out
    assert SECRET_KB in out


def test_gateway_leaves_memory_out_when_hosted_is_reachable(monkeypatch, cfg):
    _patch_secrets(monkeypatch)
    monkeypatch.setattr(context_glue, "hosted_reachable", lambda cfg: True)

    class FakeTransport:
        def __init__(self, pages):
            self.pages = list(pages)

        def get_updates(self, offset, *, limit=20, timeout_s=0):
            return self.pages.pop(0) if self.pages else []

    class Replies:
        delivers = True

        def __init__(self):
            self.sent = []

        def __call__(self, chat_id, text):
            self.sent.append((chat_id, text))

    def update(update_id, text, *, sender=7, chat=7):
        return {
            "update_id": update_id,
            "message": {
                "message_id": update_id,
                "from": {"id": sender, "is_bot": False},
                "chat": {"id": chat, "type": "private"},
                "text": text,
            },
        }

    prompts = []

    def ask(_cfg, prompt):
        prompts.append(prompt)
        return {"ok": True, "text": "ok", "model": "fake:1", "reason": "", "agent": "dispatcher"}

    transport = FakeTransport([[update(11, "how is the shop?")]])
    send = Replies()
    result = gateway.poll_once(cfg, transport, send=send, ask=ask)

    assert result["accepted"] == 1
    assert prompts
    prompt = prompts[0]
    assert SECRET_MEMORY not in prompt
    assert SECRET_KB not in prompt


def test_hosted_fallback_config_leaves_out_memory_even_when_called_local(monkeypatch):
    _patch_secrets(monkeypatch)
    cfg = {
        "workbench": {
            "runtime": {
                "provider": "ollama",
                "allow_hosted": True,
                "fallbacks": [{"provider": "anthropic", "model": "x"}],
            }
        }
    }
    out = context_glue.build_owner_context(cfg, query="what do I like", hosted=False)
    assert SECRET_MEMORY not in out
    assert SECRET_KB not in out
    out = runtime._user_profile_context(None, cfg, "q")
    assert SECRET_MEMORY not in out
    assert SECRET_KB not in out
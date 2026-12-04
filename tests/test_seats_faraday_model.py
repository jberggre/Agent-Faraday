"""J3 — FARADAY_MODEL support for seats.resolve."""
from __future__ import annotations

from faraday_ops import seats


def _cfg():
    return {
        "workbench": {"runtime": {"provider": "ollama", "model": "old"}},
        "seats": {
            "chat_providers": {
                "local": {"provider": "ollama", "model": "gemma4:12b", "private_ok": True,
                          "tools_measured": True, "context_tokens": 8192, "think": False},
                "cloud": {"provider": "openai", "base_url": "https://api.example.com/v1",
                          "model": "gpt-5", "api_key_env": "FARADAY_TEST_KEY",
                          "private_ok": False, "tools_measured": True},
            },
            "seats": {
                "desk": {"chat": ["chat:local"]},
                "cloud-desk": {"chat": ["chat:cloud"]},
            },
            "presets": {"auto": ["desk"], "deep": ["cloud-desk", "desk"]},
        },
    }


def test_resolve_honours_FARADAY_MODEL(tmp_path, monkeypatch):
    """When FARADAY_MODEL names a provider that one of the seats runs, that seat is picked."""
    cfg = _cfg()
    # cloud-desk's chat:cloud has model "gpt-5"
    monkeypatch.setenv("FARADAY_MODEL", "openai:gpt-5")
    result = seats.resolve(cfg, route="auto", prompt="hello")
    assert result.seat == "cloud-desk"
    assert result.chat_spec["model"] == "gpt-5"


def test_resolve_with_unmatched_model_behaves_as_before(tmp_path, monkeypatch):
    """When FARADAY_MODEL names a model no provider runs, normal resolution applies."""
    cfg = _cfg()
    monkeypatch.setenv("FARADAY_MODEL", "nonexistent-model")
    result = seats.resolve(cfg, route="auto", prompt="hello")
    # Falls through to _unchanged because no seat's primary matches
    assert result.seat == ""  # no usable seat matched the pinned model


def test_private_run_refuses_hosted_model_even_when_variable_names_it(tmp_path, monkeypatch):
    """A private turn still refuses a hosted model even when FARADAY_MODEL names it."""
    cfg = _cfg()
    monkeypatch.setenv("FARADAY_MODEL", "openai:gpt-5")
    result = seats.resolve(cfg, route="private", prompt="keep this secret")
    # The private preset picks "desk" which has chat:local (ollama)
    assert result.private is True
    assert result.chat_spec["provider"] == "ollama"


def test_resolve_with_bare_model_name_matches(tmp_path, monkeypatch):
    """A bare model name (no provider prefix) matches by model field."""
    cfg = _cfg()
    # gemma4:12b is the local provider's model
    monkeypatch.setenv("FARADAY_MODEL", "gemma4:12b")
    result = seats.resolve(cfg, route="auto", prompt="hello")
    assert result.seat == "desk"
    assert result.chat_spec["model"] == "gemma4:12b"

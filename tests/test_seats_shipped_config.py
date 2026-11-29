"""The shipped seats block resolves the way its comments say."""
from __future__ import annotations

from faraday_ops import config as config_mod
from faraday_ops import seats


def _cfg():
    return config_mod.load()


def test_auto_and_fast_use_the_dispatcher():
    for route in ("auto", "fast"):
        result = seats.resolve(_cfg(), route=route, prompt="rename the button")
        assert result.seat == "dispatcher" and result.chat_spec["model"] == "gemma4:12b"


def test_deep_skips_unmeasured_architect_for_build_and_uses_measured_builder():
    result = seats.resolve(_cfg(), route="deep", prompt="plan it", mode="build")
    assert result.seat == "builder" and result.chat_spec["model"] == "qwen3.6:35b-a3b"
    assert any("architect" in item and "tool" in item for item in result.skipped)


def test_off_gpu_fallback_picks_free_hosted_seat_when_key_present(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-or-key")
    cfg = _cfg()
    # The shipped config leaves the hosted free tier out of the seats; the owner opts in by adding it.
    cfg["seats"]["seats"]["builder"]["chat"].append("chat:free-cloud-nemotron")
    result = seats.resolve(cfg, route="auto", prompt="build it", mode="build", only_off_gpu=True)
    assert result.chat_spec["provider"] == "openai"
    assert result.chat_spec["free_tier"] is True


def test_the_shipped_config_sends_nothing_to_a_hosted_chat_model_by_default(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-or-key")
    result = seats.resolve(_cfg(), route="auto", prompt="build it", mode="build", only_off_gpu=True)
    assert not result.seat or result.chat_spec.get("provider") != "openai"


def test_deep_uses_the_architect_for_a_read_only_plan():
    result = seats.resolve(_cfg(), route="deep", prompt="plan it", mode="plan")
    assert result.seat == "architect" and result.chat_spec["model"] == "deepseek-r1:14b"


def test_private_is_loopback_with_no_delegate_helpers():
    result = seats.resolve(_cfg(), route="private", prompt="x")
    assert result.private is True and result.delegate_providers == []
    assert result.chat_spec["allow_hosted"] is False


def test_a_blocked_helper_is_never_offered():
    result = seats.resolve(_cfg(), route="auto", prompt="x")
    assert "freebuff" not in result.delegate_providers

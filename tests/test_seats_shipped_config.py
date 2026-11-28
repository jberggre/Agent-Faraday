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


def test_deep_falls_back_to_the_dispatcher_in_build_because_the_architect_is_unmeasured():
    result = seats.resolve(_cfg(), route="deep", prompt="plan it", mode="build")
    assert result.seat == "dispatcher"
    assert any("architect" in item and "tool" in item for item in result.skipped)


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

"""The shipped seats block resolves the way its comments say."""
from __future__ import annotations

import pytest

from faraday_ops import config as config_mod
from faraday_ops import seats


def _cfg():
    return config_mod.load()


def test_fast_and_small_talk_use_the_dispatcher():
    for route, prompt in (("auto", "hello there"), ("fast", "rename the button")):
        result = seats.resolve(_cfg(), route=route, prompt=prompt)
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


def test_the_shipped_config_sends_nothing_to_a_hosted_chat_model_by_default(monkeypatch, tmp_path):
    cfg = _cfg()
    cfg["offload"]["secrets_file"] = str(tmp_path / "missing.env")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-or-key")
    result = seats.resolve(cfg, route="auto", prompt="build it", mode="build", only_off_gpu=True)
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
    assert "gemini" not in result.delegate_providers
    assert "gemini-alt" not in result.delegate_providers
    deep = seats.resolve(_cfg(), route="deep", prompt="architecture plan", mode="plan")
    if _cfg()["seats"]["seats"]["architect"]["delegate"]:  # the public config lists no helpers until the user adds them
        assert "antigravity" in deep.delegate_providers
    else:
        assert deep.delegate_providers == []
    assert "gemini" not in deep.delegate_providers


# Measured 2026-12-01: the owner's "build me my own website" and "move my models" both went to the 12B dispatcher.
@pytest.mark.parametrize(
    "prompt",
    [
        "build me my own website. make it professional and model it after famous developers personal websites for themselves",
        "Can we have all models that are ready for my review be moved over to the \"review\" page on my desktop.",
        "make it better", "fix the login bug", "my tests fail, make them pass", "rename getUser to fetch_user everywhere",
        "add a dark mode", "Please create a page for my bakery", "can you change the colour to blue?",
        "the total in my cart is wrong when something is on sale",
        "I want a small shop page with three products and a contact form on it, in the style of the page we have now",
    ],
)
def test_work_goes_to_the_builder(prompt):
    assert seats.resolve(_cfg(), route="auto", prompt=prompt, mode="build").seat == "builder"


@pytest.mark.parametrize(
    "prompt", ["hi", "thanks!", "what time is it?", "what does this project do?", "who are you", "how do I ssh into this computer?"]
)
def test_small_talk_and_short_questions_stay_quick(prompt):
    assert seats.resolve(_cfg(), route="auto", prompt=prompt, mode="build").seat == "dispatcher"


@pytest.mark.parametrize("prompt", ["what is the best way to fix this?", "why does the build fail?", "how would you make it faster?"])
def test_a_question_about_the_code_gets_the_builder_too(prompt):
    assert seats.resolve(_cfg(), route="auto", prompt=prompt, mode="build").seat == "builder"


def test_the_owners_own_choice_of_speed_still_wins():
    assert seats.resolve(_cfg(), route="fast", prompt="build me a website", mode="build").seat == "dispatcher"


def test_private_work_goes_to_the_local_builder():
    found = seats.resolve(_cfg(), route="private", prompt="build me a website", mode="build")
    assert found.seat == "builder" and found.private

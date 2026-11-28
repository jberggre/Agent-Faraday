"""Resolver tests: the seats config is additive and skips have plain reasons."""
from __future__ import annotations

import pytest

from faraday_ops import seats
from faraday_ops.workbench.spend import SpendLedger


def _cfg(tmp_path, **runtime):
    return {
        "data_dir": str(tmp_path / "data"),
        "workbench": {"runtime": {"provider": "ollama", "model": "old", **runtime}},
        "offload": {
            "providers": [
                {"name": "copilot", "mode": "batch", "command": ["x", "{prompt}"]},
                {"name": "barred", "mode": "batch", "command": ["x", "{prompt}"],
                 "blocked_reason": "terms"},
            ]
        },
    }


def _seats_cfg(tmp_path, **runtime):
    cfg = _cfg(tmp_path, **runtime)
    cfg["seats"] = {
        "private_keywords": ["confidential"],
        "chat_providers": {
            "local": {"provider": "ollama", "model": "gemma4:12b", "private_ok": True,
                      "tools_measured": True, "context_tokens": 32768, "think": False},
            "cloud": {"provider": "openai", "base_url": "https://api.example.com/v1",
                      "model": "cloud-1", "api_key_env": "FARADAY_TEST_KEY",
                      "private_ok": False, "tools_measured": True},
        },
        "seats": {
            "dispatcher": {"chat": ["chat:local"], "delegate": ["cli:copilot", "cli:barred"]},
            "architect": {"chat": ["chat:cloud", "chat:local"], "delegate": []},
            "quick": {"chat": ["chat:local"], "delegate": []},
            "vault": {"chat": ["chat:local"], "delegate": ["cli:copilot"]},
        },
        "presets": {
            "auto": ["dispatcher"],
            "deep": ["architect", "dispatcher"],
            "fast": ["quick", "dispatcher"],
            "private": ["vault", "dispatcher"],
        },
    }
    return cfg


def _resolve(cfg, route="auto", prompt="x" * 200, **kwargs):
    kwargs.setdefault("project_private", False)
    kwargs.setdefault("session_private", False)
    return seats.resolve(cfg, route=route, prompt=prompt, **kwargs)


def test_no_seats_key_leaves_the_runtime_model_spec_unchanged(tmp_path):
    cfg = _cfg(tmp_path, fallbacks=[{"provider": "ollama", "model": "backup"}])
    result = _resolve(cfg)
    assert result.chat_spec == cfg["workbench"]["runtime"]
    assert result.context_tokens is None and result.think is None
    assert result.private is False and result.delegate_providers == []


@pytest.mark.parametrize("route,seat", [
    ("auto", "dispatcher"),
    ("deep", "architect"),
    ("fast", "quick"),
    ("private", "vault"),
])
def test_every_preset_picks_its_seat(tmp_path, route, seat):
    cfg = _seats_cfg(tmp_path, allow_hosted=True)
    result = _resolve(cfg, route=route)
    assert result.route == route
    assert result.seat == seat
    assert result.context_tokens == 32768
    assert result.think is False


def test_an_unknown_route_is_auto(tmp_path):
    assert _resolve(_seats_cfg(tmp_path), route="magic").route == "auto"


def test_a_private_keyword_in_the_prompt_locks_private(tmp_path):
    cfg = _seats_cfg(tmp_path, allow_hosted=True)
    result = _resolve(cfg, prompt="keep this CONFIDENTIAL please")
    assert result.private is True
    assert result.delegate_providers == []
    assert result.chat_spec["allow_hosted"] is False


def test_private_project_and_session_flags_are_honoured(tmp_path):
    cfg = _seats_cfg(tmp_path)
    assert seats.resolve(cfg, route="auto", prompt="x", project_private=True,
                         session_private=False).private is True
    assert seats.resolve(cfg, route="auto", prompt="x", project_private=False,
                         session_private=True).private is True


def test_a_hosted_chat_provider_is_skipped_when_private(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "test-key")
    cfg = _seats_cfg(tmp_path, allow_hosted=True)
    result = _resolve(cfg, route="deep", project_private=True)
    assert result.chat_spec["provider"] == "ollama"
    assert result.private is True  # the private preset's seats were used, so the hosted seat was never offered


def test_a_hosted_chat_provider_is_skipped_when_allow_hosted_is_false(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "test-key")
    result = _resolve(_seats_cfg(tmp_path), route="deep")
    assert result.chat_spec["provider"] == "ollama"
    assert any("allow_hosted" in item for item in result.skipped)


def test_a_hosted_chat_provider_is_skipped_without_its_api_key(tmp_path, monkeypatch):
    monkeypatch.delenv("FARADAY_TEST_KEY", raising=False)
    result = _resolve(_seats_cfg(tmp_path, allow_hosted=True), route="deep")
    assert result.chat_spec["provider"] == "ollama"
    assert any("FARADAY_TEST_KEY" in item for item in result.skipped)


def test_a_hosted_chat_provider_is_skipped_when_the_spend_check_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "test-key")
    cfg = _seats_cfg(tmp_path, allow_hosted=True)
    SpendLedger(cfg, tmp_path / "spend.db")
    result = _resolve(cfg, route="deep")
    assert result.chat_spec["provider"] == "ollama"
    assert any("spend" in item.lower() for item in result.skipped)


def test_an_unmeasured_tools_provider_is_skipped_for_build_but_not_plan(tmp_path):
    cfg = _seats_cfg(tmp_path)
    cfg["seats"]["chat_providers"]["local"]["tools_measured"] = False
    build = seats.resolve(cfg, route="auto", prompt="x", project_private=False,
                          session_private=False, mode="build")
    plan = seats.resolve(cfg, route="auto", prompt="x", project_private=False,
                         session_private=False, mode="plan")
    assert any("tools" in item.lower() for item in build.skipped)
    assert build.chat_spec["model"] == "old"
    assert plan.chat_spec["model"] == "gemma4:12b"


def test_an_image_path_or_extension_sets_the_vision_hint(tmp_path):
    cfg = _seats_cfg(tmp_path)
    assert _resolve(cfg, prompt="look at ./pictures/photo.PNG").vision_input is True
    assert _resolve(cfg, prompt="plain words", image_hint=True).vision_input is True
    assert _resolve(cfg, prompt="plain words").vision_input is False


def test_deep_and_fast_prompts_bias_the_auto_preset(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "test-key")
    cfg = _seats_cfg(tmp_path, allow_hosted=True)
    cfg["spend"] = {"monthly_cap_usd": 10, "prices": {"cloud-1": {"input": 1, "output": 1}}}
    assert _resolve(cfg, prompt="architecture").seat == "architect"
    assert _resolve(cfg, prompt="hi").seat == "quick"


def test_blocked_cli_members_are_excluded_from_delegate_providers(tmp_path):
    result = _resolve(_seats_cfg(tmp_path), route="auto")
    assert result.delegate_providers == ["copilot"]
    assert any("barred" in item and "blocked" in item for item in result.skipped)


def test_private_empties_the_delegate_list_even_with_a_local_seat(tmp_path):
    result = _resolve(_seats_cfg(tmp_path), route="private")
    assert result.private is True
    assert result.delegate_providers == []

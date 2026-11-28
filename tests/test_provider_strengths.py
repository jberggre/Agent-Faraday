"""Providers declare what they are good and bad at; a task hint orders, never filters."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from faraday_ops import config as config_mod
from faraday_ops import offload, router
from faraday_ops.workbench import delegate
from faraday_ops.workbench.tools import ToolError, _delegate_args


def _cfg(**extra: dict[str, Any]) -> dict[str, Any]:
    def provider(name: str, read_only: bool = True) -> dict[str, Any]:
        return {
            "name": name,
            "mode": "batch",
            "command": ["assistant", "{prompt}"],
            "read_only": read_only,
            "family": name,
            "capabilities": ["code", "text"],
            **extra.get(name, {}),
        }

    names = ["plain", "strong", "weak"]
    return {
        "offload": {
            "enabled": True,
            "chain": names,
            "providers": [provider(n) for n in names],
        }
    }


def _order(cfg: dict[str, Any], **kwargs: Any) -> list[str]:
    return router.plan(cfg, routing={}, **kwargs)["order"]


STRENGTHS = {"strong": {"strengths": ["review"]}, "weak": {"weak_at": ["review"]}}


def test_a_task_hint_puts_strong_first_and_weak_last_without_removing_anyone() -> None:
    cfg = _cfg(**STRENGTHS)
    assert _order(cfg) == ["plain", "strong", "weak"]
    assert _order(cfg, task="review") == ["strong", "plain", "weak"]


def test_a_task_nobody_declared_keeps_the_configured_order() -> None:
    assert _order(_cfg(**STRENGTHS), task="visual") == ["plain", "strong", "weak"]


def test_an_unknown_task_is_refused() -> None:
    with pytest.raises(router.RoutingError, match="unknown task"):
        _order(_cfg(), task="juggling")


def test_a_typo_in_a_providers_strengths_is_refused_at_load() -> None:
    cfg = _cfg(strong={"strengths": ["revew"]})
    with pytest.raises(offload.OffloadError, match="revew"):
        offload.providers(cfg)


def test_declared_strengths_are_parsed_lowercase() -> None:
    parsed = offload.providers(_cfg(strong={"strengths": ["Review"], "weak_at": ["visual"]}))
    assert parsed["strong"].strengths == ("review",)
    assert parsed["strong"].weak_at == ("visual",)


def test_delegation_with_a_task_tries_the_strong_provider_first() -> None:
    assert delegate.choose(_cfg(**STRENGTHS), [], None, task="review")[0] == "strong"


def test_a_delegate_call_may_carry_a_task_and_rejects_an_unknown_one() -> None:
    assert _delegate_args({"prompt": "x", "task": "review"})[3] == "review"
    with pytest.raises(ToolError, match="task must be"):
        _delegate_args({"prompt": "x", "task": "juggling"})


def test_the_shipped_config_records_who_is_good_at_what_and_why() -> None:
    providers = offload.providers(config_mod.load())
    assert "review" in providers["antigravity"].strengths
    assert "visual" in providers["antigravity"].strengths
    assert "implement" in providers["opencode"].strengths
    assert providers["antigravity"].read_only is False, "no provably read-only variant exists"
    assert "antigravity-review" not in providers


def _delegate_description(cfg: dict[str, Any]) -> str:
    from faraday_ops.workbench.tools import ToolRegistry

    registry = ToolRegistry()
    tools = registry.tool_definitions(cfg)
    return next(t["function"]["description"] for t in tools if t["function"]["name"] == "delegate")


def test_the_delegate_tool_tells_the_agent_who_is_good_at_what() -> None:
    text = _delegate_description(_cfg(**STRENGTHS))
    assert "strong: good at review" in text
    assert "weak: weak at review" in text
    assert "plain" not in text, "a provider with no declared strengths is not listed"
    assert "task" in text


def test_the_delegate_description_is_unchanged_when_nobody_declared_anything() -> None:
    assert "good at" not in _delegate_description(_cfg())


def test_a_broken_provider_list_does_not_break_the_tool_list() -> None:
    assert _delegate_description({"offload": {"providers": "nope"}})


def test_claude_code_is_a_paid_tier_provider_reached_by_task_not_by_default() -> None:
    import sys

    cfg = config_mod.load()
    claude = offload.providers(cfg)["claude"]
    assert "claude" not in offload.resolve_chain(cfg), "never a silent fallback: it spends the owner's quota"
    assert {"review", "integration"} <= set(claude.strengths)
    argv = offload.plan(cfg, "claude", "review it")
    assert argv[0] == "claude" and "-p" in argv
    assert "bypassPermissions" not in argv and "--dangerously-skip-permissions" not in argv
    allowed = " ".join(argv)
    assert f"Bash({Path(sys.executable).parent}/pytest:*)" in allowed
    assert "Bash(git push:*)" in argv, "pushing must be denied"


def test_claude_code_orders_after_the_free_specialists_but_ahead_of_the_rest() -> None:
    cfg = config_mod.load()
    review = router.plan(cfg, routing={}, task="review")["order"]
    assert review.index("antigravity") < review.index("claude"), "the free specialist goes first"
    assert review.index("claude") < review.index("opencode"), "then the paid specialist, then everyone else"
    assert router.plan(cfg, routing={}, task="integration")["order"][0] == "claude"
    mechanical = router.plan(cfg, routing={}, task="mechanical")["order"]
    assert mechanical[0] == "opencode" and "claude" in mechanical

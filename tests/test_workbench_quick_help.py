"""Tests for faraday_ops.workbench.quick_help.plan."""

from __future__ import annotations

from typing import Any

import pytest

from faraday_ops.offload import Provider
from faraday_ops.workbench.quick_help import plan
from faraday_ops.workbench.tools import ToolError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_provider(name: str, read_only: bool = False) -> Provider:
    return Provider(
        name=name,
        mode="batch",
        command=("echo",),
        read_only=read_only,
    )


def _make_cfg(
    providers: dict[str, Provider] | None = None,
    states_rows: list[dict[str, Any]] | None = None,
    order: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Build a minimal cfg dict with optional overrides."""
    cfg: dict[str, Any] = {
        "offload": {
            "providers": [
                {"name": n, "mode": "batch", "command": ("echo",), "read_only": p.read_only}
                for n, p in (providers or {}).items()
            ],
        },
    }
    if order is not None:
        cfg.setdefault("workbench", {})["quick_help"] = {"order": order}
    return cfg


def _make_states_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure every row has a 'reason' key."""
    result: list[dict[str, Any]] = []
    for row in rows:
        r = dict(row)
        if "reason" not in r:
            r["reason"] = ""
        result.append(r)
    return result


# ---------------------------------------------------------------------------
# a) Both helpers ready
# ---------------------------------------------------------------------------

def test_both_ready(monkeypatch):
    providers = {
        "h1": _make_provider("h1", read_only=True),
        "h2": _make_provider("h2", read_only=True),
    }
    states_rows = _make_states_rows([
        {"name": "h1", "state": "ready"},
        {"name": "h2", "state": "ready"},
    ])

    cfg = _make_cfg(providers=providers, order={"search": ["h1", "h2"]})

    monkeypatch.setattr("faraday_ops.offload.helper_states", lambda c: states_rows)
    monkeypatch.setattr("faraday_ops.offload.providers", lambda c: providers)
    names, skipped = plan(cfg, "search")

    assert names == ["h1", "h2"]
    assert skipped == []


# ---------------------------------------------------------------------------
# b) First resting, second ready
# ---------------------------------------------------------------------------

def test_first_resting(monkeypatch):
    providers = {
        "h1": _make_provider("h1", read_only=True),
        "h2": _make_provider("h2", read_only=True),
    }
    states_rows = _make_states_rows([
        {"name": "h1", "state": "resting", "reason": "resting until 18:00"},
        {"name": "h2", "state": "ready"},
    ])

    cfg = _make_cfg(providers=providers, order={"search": ["h1", "h2"]})

    monkeypatch.setattr("faraday_ops.offload.helper_states", lambda c: states_rows)
    monkeypatch.setattr("faraday_ops.offload.providers", lambda c: providers)
    names, skipped = plan(cfg, "search")

    assert names == ["h2"]
    assert skipped == [("h1", "resting until 18:00")]


# ---------------------------------------------------------------------------
# c) Default orders for each kind
# ---------------------------------------------------------------------------

def test_default_order_search(monkeypatch):
    providers = {
        "gemini": _make_provider("gemini", read_only=True),
        "gemini-alt": _make_provider("gemini-alt", read_only=True),
        "copilot": _make_provider("copilot", read_only=False),
        "copilot-review": _make_provider("copilot-review", read_only=True),
    }
    states_rows = _make_states_rows([
        {"name": "gemini", "state": "ready"},
        {"name": "gemini-alt", "state": "ready"},
        {"name": "copilot", "state": "ready"},
        {"name": "copilot-review", "state": "ready"},
    ])

    cfg = _make_cfg(providers=providers)

    monkeypatch.setattr("faraday_ops.offload.helper_states", lambda c: states_rows)
    monkeypatch.setattr("faraday_ops.offload.providers", lambda c: providers)
    names, skipped = plan(cfg, "search")

    assert names == ["gemini", "gemini-alt", "copilot-review"]
    assert skipped == []


def test_default_order_answer(monkeypatch):
    providers = {
        "copilot": _make_provider("copilot", read_only=False),
        "copilot-review": _make_provider("copilot-review", read_only=True),
        "gemini": _make_provider("gemini", read_only=True),
        "opencode-zen": _make_provider("opencode-zen", read_only=False),
        "qwen": _make_provider("qwen", read_only=True),
    }
    states_rows = _make_states_rows([
        {"name": "copilot", "state": "ready"},
        {"name": "copilot-review", "state": "ready"},
        {"name": "gemini", "state": "ready"},
        {"name": "opencode-zen", "state": "ready"},
        {"name": "qwen", "state": "ready"},
    ])

    cfg = _make_cfg(providers=providers)

    monkeypatch.setattr("faraday_ops.offload.helper_states", lambda c: states_rows)
    monkeypatch.setattr("faraday_ops.offload.providers", lambda c: providers)
    names, skipped = plan(cfg, "answer")

    assert names == ["copilot-review", "gemini", "qwen"]
    assert skipped == [("opencode-zen", "can write files; not used for quick help")]


def test_default_order_code(monkeypatch):
    providers = {
        "copilot": _make_provider("copilot", read_only=False),
        "copilot-review": _make_provider("copilot-review", read_only=True),
        "gemini": _make_provider("gemini", read_only=True),
        "opencode-zen": _make_provider("opencode-zen", read_only=False),
        "qwen": _make_provider("qwen", read_only=True),
    }
    states_rows = _make_states_rows([
        {"name": "copilot", "state": "ready"},
        {"name": "copilot-review", "state": "ready"},
        {"name": "gemini", "state": "ready"},
        {"name": "opencode-zen", "state": "ready"},
        {"name": "qwen", "state": "ready"},
    ])

    cfg = _make_cfg(providers=providers)

    monkeypatch.setattr("faraday_ops.offload.helper_states", lambda c: states_rows)
    monkeypatch.setattr("faraday_ops.offload.providers", lambda c: providers)
    names, skipped = plan(cfg, "code")

    assert names == ["copilot-review", "gemini", "qwen"]
    assert skipped == [("opencode-zen", "can write files; not used for quick help")]


# ---------------------------------------------------------------------------
# d) Unknown helper name not in providers
# ---------------------------------------------------------------------------

def test_unknown_helper_skipped(monkeypatch):
    providers = {
        "h1": _make_provider("h1", read_only=True),
    }
    states_rows = _make_states_rows([
        {"name": "h1", "state": "ready"},
    ])

    cfg = _make_cfg(providers=providers, order={"search": ["h1", "ghost"]})

    monkeypatch.setattr("faraday_ops.offload.helper_states", lambda c: states_rows)
    monkeypatch.setattr("faraday_ops.offload.providers", lambda c: providers)
    names, skipped = plan(cfg, "search")

    assert names == ["h1"]
    assert skipped == [("ghost", "not configured")]


# ---------------------------------------------------------------------------
# e) Unknown kind raises ToolError
# ---------------------------------------------------------------------------

def test_unknown_kind_raises(monkeypatch):
    cfg = _make_cfg()

    monkeypatch.setattr("faraday_ops.offload.helper_states", lambda c: [])
    monkeypatch.setattr("faraday_ops.offload.providers", lambda c: {})
    with pytest.raises(ToolError) as exc_info:
        plan(cfg, "chat")
    assert "unknown quick_help kind" in str(exc_info.value).lower()

"""What the owner approved is what is sent, to the helper they saw."""
from __future__ import annotations

import threading
from typing import Any

from faraday_ops.workbench import consent
from faraday_ops.workbench import delegate, tools
from faraday_ops.workbench.tools import ToolRegistry
from test_delegate_fallback import _two_writers
from test_workbench_delegate import _context
from test_workbench_quick_help_tool import _context as _qh_context

ARGS = {"prompt": "build it", "need": ["write"], "task": "implement"}


def _setup(tmp_path, monkeypatch, order):
    cfg = _two_writers(tmp_path)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    ctx = _context(tmp_path, cfg)
    monkeypatch.setattr(delegate, "choose", lambda **_k: list(order))
    calls: list[tuple[str, str]] = []

    def run(_cfg: dict[str, Any], name: str, prompt: str, **_kw: Any) -> dict[str, Any]:
        calls.append((name, prompt))
        return {"ok": True, "reason": "", "stdout": "done"}

    monkeypatch.setattr(tools.offload_mod, "run", run)
    return ctx, calls


def test_a_helper_that_changed_after_the_preview_is_not_asked(tmp_path, monkeypatch):
    ctx, calls = _setup(tmp_path, monkeypatch, ["one", "two"])
    registry = ToolRegistry()
    preview = registry.preview("delegate", ARGS, ctx)
    assert preview.target == "build:one"
    monkeypatch.setattr(delegate, "choose", lambda **_k: ["two", "one"])
    result = registry.call("delegate", ARGS, ctx)
    assert not result.ok
    assert "the helper changed; ask again" in result.error
    assert calls == []


def test_the_approved_helper_is_asked_when_nothing_changed(tmp_path, monkeypatch):
    ctx, calls = _setup(tmp_path, monkeypatch, ["one", "two"])
    registry = ToolRegistry()
    registry.preview("delegate", ARGS, ctx)
    result = registry.call("delegate", ARGS, ctx)
    assert result.ok
    assert [name for name, _ in calls] == ["one"]


def test_the_preview_shows_exactly_what_is_sent(tmp_path, monkeypatch):
    ctx, calls = _setup(tmp_path, monkeypatch, ["one", "two"])
    registry = ToolRegistry()
    args = {**ARGS, "prompt": "x" * 7000}
    preview = registry.preview("delegate", args, ctx)
    assert registry.call("delegate", args, ctx).ok
    sent = calls[0][1]
    assert len(sent) >= 7000
    assert preview.diff.startswith(sent)


def test_a_quick_help_helper_that_changed_after_the_preview_is_not_asked(tmp_path, monkeypatch):
    ctx = _qh_context(tmp_path, {})
    order = [["h1", "h2"]]
    monkeypatch.setattr("faraday_ops.workbench.quick_help.plan", lambda c, k: (list(order[0]), []))
    calls: list[str] = []
    monkeypatch.setattr("faraday_ops.workbench.tools.offload_mod.run", lambda *a, **k: calls.append(a[1]) or {"ok": True, "stdout": "hi"})
    registry = ToolRegistry()
    args = {"question": "q", "kind": "search"}
    assert registry.preview("quick_help", args, ctx).target == "ask:h1"
    order[0] = ["h2", "h1"]
    result = registry.call("quick_help", args, ctx)
    assert not result.ok
    assert "the helper changed; ask again" in result.error
    assert calls == []


def test_a_helper_allowed_to_answer_is_not_a_write_fallback(tmp_path, monkeypatch):
    ctx, calls = _setup(tmp_path, monkeypatch, ["one", "two"])
    consent.grant(ctx.cfg, str(ctx.workspace.resolve()), "two")
    monkeypatch.setattr(tools.offload_mod, "run", lambda _c, name, prompt, **_k: calls.append((name, prompt)) or {"ok": False, "reason": "quota", "stdout": ""})
    result = ToolRegistry().call("delegate", ARGS, ctx)
    assert not result.ok
    assert [name for name, _ in calls] == ["one"]


def test_cancelling_a_run_reaches_the_delegate_helper(tmp_path, monkeypatch):
    ctx, _calls = _setup(tmp_path, monkeypatch, ["one", "two"])
    event = threading.Event()
    object.__setattr__(ctx, "cancel", event)
    seen: list[Any] = []
    monkeypatch.setattr(
        tools.offload_mod,
        "run",
        lambda _c, name, prompt, **kw: seen.append(kw.get("cancel")) or {"ok": True, "stdout": "x", "reason": ""},
    )
    assert ToolRegistry().call("delegate", ARGS, ctx).ok
    assert seen == [event]


def test_cancelling_a_run_reaches_the_quick_help_helper(tmp_path, monkeypatch):
    ctx = _qh_context(tmp_path, {})
    event = threading.Event()
    object.__setattr__(ctx, "cancel", event)
    monkeypatch.setattr("faraday_ops.workbench.quick_help.plan", lambda c, k: (["h1"], []))
    seen: list[Any] = []
    monkeypatch.setattr(
        tools.offload_mod,
        "run",
        lambda _c, name, prompt, **kw: seen.append(kw.get("cancel")) or {"ok": True, "stdout": "x", "reason": ""},
    )
    assert ToolRegistry().call("quick_help", {"question": "q", "kind": "search"}, ctx).ok
    assert seen == [event]

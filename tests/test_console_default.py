"""Bare `faraday` must start the new console, not the legacy harness."""
from __future__ import annotations

import io
import sys

from faraday_ops import repl, tui
from faraday_ops.tui import app as console_app
from faraday_ops.tui import legacy as legacy_app

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


def test_the_package_alias_is_the_new_console():
    assert tui.FaradayTUI is console_app.FaradayConsole
    assert tui.LegacyFaradayTUI is legacy_app.FaradayTUI


def test_the_console_entry_points_are_the_new_app():
    assert tui.run.__module__ == "faraday_ops.tui.app"
    assert tui.run_if_interactive.__module__ == "faraday_ops.tui.app"


def _run_line_mode(monkeypatch, tmp_path, *, env=None):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(repl, "save_session", lambda state: None)
    monkeypatch.setattr(repl.ReplState, "snapshot", lambda self: {})
    monkeypatch.setattr(repl.state_view_mod, "status_line", lambda snap: "status")
    out = io.StringIO()
    code = repl.run(CFG, stream=out)
    return code, out.getvalue()


def test_a_pipe_is_told_why_it_is_in_line_mode(monkeypatch, tmp_path):
    code, printed = _run_line_mode(monkeypatch, tmp_path)

    assert code == 0
    assert "console not started: stdin/stdout is not a terminal" in printed


def test_a_disabled_console_is_named(monkeypatch, tmp_path):
    code, printed = _run_line_mode(monkeypatch, tmp_path, env={"FARADAY_TUI": "0"})

    assert code == 0
    assert "FARADAY_TUI is disabled" in printed


# -- offload.console_default: local unless routing is switched on ------------------


def _turn(monkeypatch, *, console_default=None, provider=""):
    """Run one console turn with the router and both answer paths faked."""
    offload = {"providers": [], "chain": ["gemini", "qwen"]}
    if console_default is not None:
        offload["console_default"] = console_default
    state = repl.ReplState(cfg={"models": {"roster": {}}, "offload": offload, "daemon": {}})
    state.session.provider = provider
    seen = {"route": 0, "local": 0, "run": []}

    def route(*_args, **_kwargs):
        seen["route"] += 1
        return "routed"

    def local(*_args, **_kwargs):
        seen["local"] += 1
        return {"ok": True, "stdout": "local answer"}

    def run(_cfg, name, *_args, **_kwargs):
        seen["run"].append(name)
        return {"ok": True, "stdout": f"answer from {name}"}

    monkeypatch.setattr(repl.router_mod, "route", route)
    monkeypatch.setattr(repl, "_local_report", local)
    monkeypatch.setattr(repl.offload_mod, "run", run)
    result = repl.handle(state, "hello")
    return result, seen


def test_an_absent_console_default_answers_locally(monkeypatch):
    result, seen = _turn(monkeypatch)
    assert result["ok"] is True
    assert seen == {"route": 0, "local": 1, "run": []}


def test_console_default_local_answers_locally(monkeypatch):
    _result, seen = _turn(monkeypatch, console_default="local")
    assert seen == {"route": 0, "local": 1, "run": []}


def test_an_unknown_console_default_is_treated_as_local(monkeypatch):
    _result, seen = _turn(monkeypatch, console_default="anything-else")
    assert seen["route"] == 0 and seen["local"] == 1


def test_console_default_auto_walks_the_router(monkeypatch):
    _result, seen = _turn(monkeypatch, console_default="auto")
    assert seen["route"] == 1 and seen["run"] == ["routed"] and seen["local"] == 0


def test_a_session_provider_wins_in_both_modes(monkeypatch):
    for mode in ("auto", "local", None):
        _result, seen = _turn(monkeypatch, console_default=mode, provider="chosen")
        assert seen["route"] == 0 and seen["run"] == ["chosen"], mode

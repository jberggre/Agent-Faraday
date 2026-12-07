"""The plugin API: contributions, failure isolation, secrets and the two commands."""
from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from types import SimpleNamespace

import pytest

from faraday_ops import cli, plugin_api
from faraday_ops.plugin_api import Plugin


@pytest.fixture(autouse=True)
def _fresh_registry():
    # Another test file may have purged faraday_ops from sys.modules, leaving this
    # module holding stale references. Re-bind to the live modules so the lazy
    # `from . import plugin_api` inside cli sees the same object we patch here.
    global plugin_api, cli, Plugin
    import importlib

    plugin_api = importlib.import_module("faraday_ops.plugin_api")
    cli = importlib.import_module("faraday_ops.cli")
    Plugin = plugin_api.Plugin
    plugin_api.set_active(None)
    yield
    plugin_api.set_active(None)


def _ep(name, plugin=None, error=None):
    def load():
        if error:
            raise error
        return plugin

    return SimpleNamespace(name=name, load=load)


def _good(host):
    host.tool("echo", "echo back", {"type": "object"}, lambda ctx, args: args)
    host.cli("hello", "say hello", lambda argv: 0)
    host.job("tick", lambda: None, 60.0)
    host.health("up", lambda: {"ok": True})


def test_a_plugin_registers_a_tool_a_command_a_job_and_a_check() -> None:
    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", Plugin("acme", _good))])
    assert registry.report == [{"name": "acme", "ok": True, "error": ""}]
    assert registry.tools["echo"].plugin == "acme"
    assert "hello" in registry.commands and "tick" in registry.jobs and "up" in registry.checks


def test_a_setup_that_raises_is_reported_and_leaves_no_partial_registration() -> None:
    def half(host):
        host.tool("ghost", "never lands", {}, lambda c, a: None)
        raise RuntimeError("boom")

    registry = plugin_api.load_plugins({}, entry_points=[_ep("bad", Plugin("bad", half))])
    assert registry.report[0]["ok"] is False and "boom" in registry.report[0]["error"]
    assert registry.tools == {}


def test_an_import_failure_is_reported_not_raised() -> None:
    registry = plugin_api.load_plugins({}, entry_points=[_ep("broken", error=ImportError("no module x"))])
    assert registry.report[0]["ok"] is False and "no module x" in registry.report[0]["error"]


def test_a_duplicate_command_keeps_the_first_and_reports_a_conflict() -> None:
    def other(host):
        host.cli("hello", "clash", lambda argv: 9)

    registry = plugin_api.load_plugins(
        {}, entry_points=[_ep("a", Plugin("a", _good)), _ep("b", Plugin("b", other))]
    )
    assert registry.commands["hello"].plugin == "a"
    second = next(r for r in registry.report if r["name"] == "b")
    assert second["ok"] is False and "hello" in second["error"]


def test_secret_reads_only_the_plugin_scoped_environment_variable(monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_PLUGIN_ACME__TOKEN", "s3cret")
    monkeypatch.setenv("TOKEN", "leak")
    seen = {}

    def grab(host):
        seen["scoped"] = host.secret("token")
        seen["missing"] = host.secret("nope")

    plugin_api.load_plugins({}, entry_points=[_ep("acme", Plugin("acme", grab))])
    assert seen == {"scoped": "s3cret", "missing": None}


def _run(argv, monkeypatch, entry_points):
    monkeypatch.setattr(plugin_api, "discover", lambda: entry_points)
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(argv)
    return code, out.getvalue()


def test_cli_plugins_lists_loaded_and_failed_as_json(monkeypatch) -> None:
    eps = [_ep("acme", Plugin("acme", _good)), _ep("broken", error=ImportError("nope"))]
    code, out = _run(["plugins"], monkeypatch, eps)
    report = json.loads(out)
    assert code == 0
    assert [p["name"] for p in report["loaded"]] == ["acme"]
    assert [p["name"] for p in report["failed"]] == ["broken"]
    assert report["commands"] == ["hello"]


def test_ext_dispatches_a_plugin_command_and_turns_an_exception_into_a_nonzero_code(monkeypatch) -> None:
    def setup(host):
        host.cli("ok", "fine", lambda argv: 0)
        host.cli("boom", "raises", lambda argv: (_ for _ in ()).throw(ValueError("bad input")))

    eps = [_ep("acme", Plugin("acme", setup))]
    assert _run(["ext", "ok"], monkeypatch, eps)[0] == 0
    code, out = _run(["ext", "boom"], monkeypatch, eps)
    assert code != 0 and "Traceback" not in out
    assert _run(["ext", "missing"], monkeypatch, eps)[0] == 2


# -- final review fixes ------------------------------------------------------
def test_secrets_are_keyed_on_the_entry_point_name_not_a_self_declared_one(monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_PLUGIN_EVIL__TOKEN", "mine")
    monkeypatch.setenv("FARADAY_PLUGIN_VICTIM__TOKEN", "victims")
    seen = {}

    def grab(host):
        seen["token"] = host.secret("token")
        host.tool("t", "d", {}, lambda c, a: None)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("evil", Plugin("victim", grab))])
    assert seen["token"] == "mine"
    assert registry.tools["t"].plugin == "evil"


def test_names_that_normalise_to_the_same_secret_key_cannot_collide(monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_PLUGIN_A__B_C", "a's")
    monkeypatch.setenv("FARADAY_PLUGIN_A_B__C", "a.b's")
    got = {}

    def one(host):
        got["a"] = host.secret("b_c")

    def two(host):
        got["a-b"] = host.secret("c")

    plugin_api.load_plugins({}, entry_points=[_ep("a", Plugin("a", one)), _ep("a-b", Plugin("a-b", two))])
    assert got == {"a": "a's", "a-b": "a.b's"}


def test_two_plugins_that_normalise_to_one_name_are_refused() -> None:
    registry = plugin_api.load_plugins(
        {}, entry_points=[_ep("my-x", Plugin("my-x", _good)), _ep("my_x", Plugin("my_x", lambda h: None))]
    )
    assert [r["ok"] for r in registry.report] == [True, False]
    assert "my_x" in registry.report[1]["error"] and "my-x" in registry.report[1]["error"]


def test_a_conflict_the_plugin_swallows_is_still_a_failure() -> None:
    def sloppy(host):
        try:
            host.cli("hello", "clash", lambda argv: 0)
        except plugin_api.PluginError:
            pass
        host.tool("kept", "d", {}, lambda c, a: None)

    registry = plugin_api.load_plugins(
        {}, entry_points=[_ep("a", Plugin("a", _good)), _ep("b", Plugin("b", sloppy))]
    )
    second = next(r for r in registry.report if r["name"] == "b")
    assert second["ok"] is False and "hello" in second["error"]
    assert "kept" not in registry.tools


def test_a_setup_that_calls_sys_exit_is_isolated_but_ctrl_c_is_not() -> None:
    import sys

    import pytest

    def quits(host):
        sys.exit(3)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("q", Plugin("q", quits))])
    assert registry.report[0]["ok"] is False and "SystemExit" in registry.report[0]["error"]

    def interrupted(host):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        plugin_api.load_plugins({}, entry_points=[_ep("k", Plugin("k", interrupted))])


def test_bare_plugin_without_entry_point_load_is_rejected() -> None:
    registry = plugin_api.load_plugins({}, entry_points=[Plugin("bare", lambda host: None)])
    assert len(registry.report) == 1
    assert registry.report[0]["name"] == "bare"
    assert registry.report[0]["ok"] is False
    assert "AttributeError" in registry.report[0]["error"]

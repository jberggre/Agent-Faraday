"""A plugin write tool can be covered by an approved plan (C13)."""
from __future__ import annotations

from types import SimpleNamespace

from faraday_ops import plugin_api
from faraday_ops.plugin_api import Plugin
from faraday_ops.workbench import planned
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest


def _ep(name, plugin):
    return SimpleNamespace(name=name, load=lambda: plugin)


def _write_plugin(host):
    host.tool("demo_write", "writes a.demo", {}, lambda ctx, args: None, kind="write", plan_cover=True)


def _note_plugin(host):
    host.tool("demo_note", "reads a.demo", {}, lambda ctx, args: None, kind="read", plan_cover=True)


def _multi_plugin(host):
    host.tool("demo_write", "writes a.demo", {}, lambda ctx, args: None, kind="write", plan_cover=True, multi_target=True)


def _multi_no_cover(host):
    host.tool("demo_write", "writes a.demo", {}, lambda ctx, args: None, kind="write", multi_target=True)


def _active(setup):
    plugin_api.set_active(plugin_api.load_plugins({}, entry_points=[_ep("demo", Plugin("demo", setup))]))


def test_a_plugin_write_tool_is_covered_by_an_agreed_plan():
    _active(_write_plugin)
    assert planned.covers(
        frozenset({("write", "a.demo")}), "write", "a.demo", network=False, tool="demo_write"
    ) is True


def test_a_plugin_tool_without_plan_cover_is_not_covered():
    def setup(host):
        host.tool("demo_write", "writes a.demo", {}, lambda ctx, args: None, kind="write")

    _active(setup)
    assert planned.covers(
        frozenset({("write", "a.demo")}), "write", "a.demo", network=False, tool="demo_write"
    ) is False


def test_a_multi_part_target_needs_every_part_approved():
    _active(_multi_plugin)
    both = frozenset({("write", "a.demo"), ("write", "b.demo")})
    assert planned.covers(both, "write", "a.demo, b.demo", network=False, tool="demo_write") is True
    assert planned.covers(
        frozenset({("write", "a.demo")}), "write", "a.demo, b.demo", network=False, tool="demo_write"
    ) is False
    # Without multi_target the whole string must have been agreed.
    def setup(host):
        host.tool("demo_write", "writes a.demo", {}, lambda ctx, args: None, kind="write", plan_cover=True)

    _active(setup)
    assert planned.covers(
        frozenset({("write", "a.demo, b.demo")}), "write", "a.demo, b.demo", network=False, tool="demo_write"
    ) is True
    assert planned.covers(
        frozenset({("write", "a.demo")}), "write", "a.demo, b.demo", network=False, tool="demo_write"
    ) is False


def test_the_core_tools_cover_exactly_as_before():
    agreed = frozenset({("write", "a.py")})
    assert planned.covers(agreed, "write", "a.py", network=False, tool="fs_write") is True
    assert planned.covers(agreed, "write", "b.py", network=False, tool="fs_write") is False
    shell = frozenset({("shell", "ls")})
    assert planned.covers(shell, "shell", "ls", network=False, tool="shell_run") is True
    assert planned.covers(shell, "shell", "rm", network=False, tool="shell_run") is False
    assert "fs_write" in planned.COVERED_TOOLS["write"]


def test_a_plugin_tool_cannot_be_covered_for_a_kind_a_plan_cannot_agree():
    # load_plugins catches PluginError and records it in registry.report
    plugin_api.set_active(plugin_api.load_plugins({}, entry_points=[_ep("demo", Plugin("demo", _note_plugin))]))
    assert any("plan_cover" in r.get("error", "") for r in plugin_api.active().report)
    plugin_api.set_active(plugin_api.load_plugins({}, entry_points=[_ep("demo", Plugin("demo", _multi_no_cover))]))
    assert any("multi_target" in r.get("error", "") for r in plugin_api.active().report)


def test_a_network_request_is_never_covered():
    _active(_write_plugin)
    assert planned.covers(
        frozenset({("write", "a.demo")}), "write", "a.demo", network=True, tool="demo_write"
    ) is False


def test_plan_cover_is_looked_up_at_call_time():
    _active(_write_plugin)
    plugin_api.set_active(plugin_api.Registry())
    assert planned.covers(
        frozenset({("write", "a.demo")}), "write", "a.demo", network=False, tool="demo_write"
    ) is False


def test_a_plugin_write_tool_that_ran_counts_as_a_change():
    _active(_write_plugin)
    control = SimpleNamespace(request=RunRequest("p", "/w"), activity=[("demo_write", "a.demo", True)])
    assert AgentRuntime._claims_unchanged(control, "I changed a.demo and updated the README.md.") is False
    plugin_api.set_active(plugin_api.Registry())
    assert AgentRuntime._claims_unchanged(control, "I changed a.demo and updated the README.md.") is True
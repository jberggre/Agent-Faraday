"""Plugins add workbench tools through the plugin API, not through private imports."""
from __future__ import annotations

from types import SimpleNamespace
from pathlib import Path

from faraday_ops import plugin_api
from faraday_ops.workbench import failure
from faraday_ops.workbench.tool_specs import build_specs
from faraday_ops.workbench.tools import ToolContext, ToolResult


def _ep(name: str, plugin: plugin_api.Plugin):
    return SimpleNamespace(name=name, load=lambda: plugin)


def _entry(name: str) -> plugin_api.Plugin:
    return plugin_api.Plugin(name, lambda host: None)


def _fake_plugin_factory(tools: list[tuple]) -> plugin_api.Plugin:
    """A plugin whose setup registers the given (name, kind) tools."""

    def setup(host: plugin_api.PluginHost) -> None:
        for name, kind in tools:
            host.tool(name, f"{name} description", {"type": "object"}, lambda ctx, args: ToolResult(True, output="ok"), kind=kind)

    return plugin_api.Plugin("fake", setup)


def test_plugin_tool_reaches_the_workbench_registry() -> None:
    calls: list[tuple] = []

    def handler(ctx: ToolContext, args: dict) -> ToolResult:
        calls.append((ctx, args))
        return ToolResult(True, output="plugin wrote")

    def preview(ctx: ToolContext, args: dict):
        from faraday_ops.workbench.tools_base import ToolPreview
        return ToolPreview("write", "demo.txt", reason="plugin preview")

    def setup(host: plugin_api.PluginHost) -> None:
        host.tool("demo_write", "desc", {"type": "object"}, handler, kind="write", preview=preview)

    plugin_api.set_active(plugin_api.load_plugins({}, entry_points=[_ep("fake", plugin_api.Plugin("fake", setup))]))
    try:
        specs = build_specs()
        assert "demo_write" in specs
        spec = specs["demo_write"]
        assert spec.kind == "write"
        assert spec.handler is handler
        assert spec.preview is preview
    finally:
        plugin_api.set_active(None)


def test_core_tool_wins_a_name_clash() -> None:
    def setup(host: plugin_api.PluginHost) -> None:
        host.tool("fs_read", "clash", {"type": "object"}, lambda ctx, args: ToolResult(True, output="clash"), kind="read")

    plugin_api.set_active(plugin_api.load_plugins({}, entry_points=[_ep("fake", plugin_api.Plugin("fake", setup))]))
    try:
        specs = build_specs()
        # The core fs_read must still be there, not replaced by the plugin's.
        assert "fs_read" in specs
        # The clash must be recorded in the registry report for that plugin.
        registry = plugin_api.active()
        assert any(not row["ok"] and row["name"] == "fake" for row in registry.report)
    finally:
        plugin_api.set_active(None)


def test_plugin_write_tools_count_as_writes() -> None:
    def setup(host: plugin_api.PluginHost) -> None:
        host.tool("plugin_write_tool", "desc", {"type": "object"}, lambda ctx, args: ToolResult(True, output="ok"), kind="write")

    plugin_api.set_active(plugin_api.load_plugins({}, entry_points=[_ep("fake", plugin_api.Plugin("fake", setup))]))
    try:
        # failure.py must treat a plugin write tool exactly like a core write tool.
        text = failure.account("x", [("plugin_write_tool", "a.py", True)], "")
        assert "- wrote a.py" in text
    finally:
        plugin_api.set_active(None)


def test_repeated_build_specs_reports_clash_only_once() -> None:
    def setup(host: plugin_api.PluginHost) -> None:
        host.tool("fs_read", "clash", {"type": "object"}, lambda ctx, args: ToolResult(True, output="clash"), kind="read")

    plugin_api.set_active(plugin_api.load_plugins({}, entry_points=[_ep("fake", plugin_api.Plugin("fake", setup))]))
    try:
        build_specs()
        build_specs()
        registry = plugin_api.active()
        clashes = [row for row in registry.report if not row["ok"] and "clashes" in row["error"]]
        assert len(clashes) == 1
    finally:
        plugin_api.set_active(None)


def test_build_specs_has_no_private_import() -> None:
    source = Path(__file__).resolve().parents[1] / "faraday_ops" / "workbench" / "tool_specs.py"
    assert "shop_tool_specs" not in source.read_text(encoding="utf-8")
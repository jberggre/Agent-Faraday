"""Tests for plugin-provided modules replacing optional.pack()."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from faraday_ops import plugin_api


def test_provided_returns_what_a_plugin_provides() -> None:
    """A plugin that calls host.provide("orders", obj) makes provided("orders") return obj."""
    obj = object()

    def setup(host):
        host.provide("orders", obj)

    fake = SimpleNamespace(name="fake_plugin", load=lambda: plugin_api.Plugin("fake_plugin", setup))
    plugin_api.set_active(plugin_api.load_plugins({}, entry_points=[fake]))
    assert plugin_api.provided("orders") is obj


def test_provided_is_none_when_nothing_provides_it() -> None:
    """When no plugin provides a name, provided() returns None."""
    assert plugin_api.provided("nonexistent") is None


def test_two_plugins_providing_one_name_is_a_conflict() -> None:
    """The second plugin is reported not ok; the first keeps the name."""
    obj1 = object()
    obj2 = object()

    def setup1(host):
        host.provide("shared", obj1)

    def setup2(host):
        host.provide("shared", obj2)

    ep1 = SimpleNamespace(name="plugin1", load=lambda: plugin_api.Plugin("plugin1", setup1))
    ep2 = SimpleNamespace(name="plugin2", load=lambda: plugin_api.Plugin("plugin2", setup2))
    registry = plugin_api.load_plugins({}, entry_points=[ep1, ep2])

    # First plugin succeeds, second fails
    assert registry.report[0]["ok"] is True
    assert registry.report[1]["ok"] is False
    assert "shared" in registry.report[1]["error"]
    # First plugin's value is kept
    assert registry.provides["shared"] is obj1


def test_tests_never_see_installed_plugins() -> None:
    """Inside a test, active() is the empty registry set by conftest."""
    registry = plugin_api.active()
    assert isinstance(registry, plugin_api.Registry)
    assert registry.provides == {}


def test_core_no_longer_uses_optional_pack() -> None:
    """faraday_ops/optional.py does not exist, and no .py file under faraday_ops, mcp_servers, daemons or tests contains 'optional import pack' or a call plugin_api.provided(" (skip this test file itself)."""
    # Check optional.py is gone
    optional_path = Path(__file__).resolve().parent.parent / "faraday_ops" / "optional.py"
    assert not optional_path.exists(), f"{optional_path} still exists"

    # Check no file imports pack from optional or calls pack( with a string literal
    root = Path(__file__).resolve().parent.parent
    dirs_to_check = ["faraday_ops", "mcp_servers", "daemons", "tests"]
    violations = []
    for dir_name in dirs_to_check:
        dir_path = root / dir_name
        if not dir_path.exists():
            continue
        for py_file in dir_path.rglob("*.py"):
            # Skip this test file itself
            if py_file.name == "test_plugin_provide.py":
                continue
            try:
                content = py_file.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            # Check for "optional import pack" or a call to pack( with a string literal
            if "optional import pack" in content:
                violations.append(str(py_file.relative_to(root)))
            elif 'pack("' in content and 'struct.pack("' not in content and 'struct.unpack("' not in content:
                violations.append(str(py_file.relative_to(root)))

    assert not violations, f"Files still using pack(): {violations}"
"""Plugin hooks: web tabs, console views and config sections registration."""
from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

from faraday_ops import cli, doctor, plugin_api
from faraday_ops.plugin_api import Plugin


# ---------------------------------------------------------------------------
# Helpers (same style as tests/test_plugin_api.py)
# ---------------------------------------------------------------------------

def _ep(name, plugin=None, error=None):
    def load():
        if error:
            raise error
        return plugin

    return SimpleNamespace(name=name, load=load)


_BASE: list[Path] = []


@pytest.fixture(autouse=True)
def _under_tmp_path(tmp_path: Path):
    """Every directory these tests make lives under pytest's tmp_path and is cleaned up."""
    _BASE[:] = [tmp_path]
    yield
    _BASE.clear()


def _make_tmp_dir() -> Path:
    directory = _BASE[0] / f"dir{len(list(_BASE[0].iterdir()))}"
    directory.mkdir()
    return directory


# ---------------------------------------------------------------------------
# Test 1: a plugin registers a tab, a view and a section
# ---------------------------------------------------------------------------

def test_a_plugin_registers_a_tab_a_view_and_a_section() -> None:
    """All three appear in the registry with the plugin's name."""
    static_dir = _make_tmp_dir()

    def setup(host):
        host.web_tab("my-tab", "My Tab", static_dir, api=lambda ctx: {})
        host.console_view("my-view", "My View", factory=lambda: object())
        host.config_section(
            "acme-sync",
            schema={"type": "object", "properties": {"port": {"type": "integer"}}},
            defaults={"port": 8080},
        )

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", Plugin("acme", setup))])
    assert registry.report == [{"name": "acme", "ok": True, "error": ""}]
    assert "my-tab" in registry.web_tabs
    assert registry.web_tabs["my-tab"].plugin == "acme"
    assert "my-view" in registry.console_views
    assert registry.console_views["my-view"].plugin == "acme"
    assert "acme-sync" in registry.config_sections
    assert registry.config_sections["acme-sync"].plugin == "acme"


# ---------------------------------------------------------------------------
# Test 2: reserved ids are refused
# ---------------------------------------------------------------------------

def test_reserved_ids_are_refused() -> None:
    """A web tab named 'logs' and a console view named 'settings' each end as
    a failed report line with nothing registered."""
    static_dir = _make_tmp_dir()

    def setup(host):
        host.web_tab("logs", "Logs", static_dir)
        # This line is unreachable because the first call raises.

    registry = plugin_api.load_plugins({}, entry_points=[_ep("a", Plugin("a", setup))])
    assert registry.report[0]["ok"] is False and "logs" in registry.report[0]["error"]
    assert "logs" not in registry.web_tabs

    # Console view with reserved id
    def setup2(host):
        host.console_view("settings", "Settings", factory=lambda: object())

    registry2 = plugin_api.load_plugins({}, entry_points=[_ep("b", Plugin("b", setup2))])
    assert registry2.report[0]["ok"] is False and "settings" in registry2.report[0]["error"]
    assert "settings" not in registry2.console_views


# ---------------------------------------------------------------------------
# Test 3: invalid ids and titles are refused
# ---------------------------------------------------------------------------

def test_invalid_ids_and_titles_are_refused() -> None:
    """'Bad Id', 'x', a 33-character id, an empty title, a 41-character title."""
    static_dir = _make_tmp_dir()

    def setup(host):
        # "Bad Id" has a space and uppercase
        host.web_tab("Bad Id", "Title", static_dir)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("a", Plugin("a", setup))])
    assert registry.report[0]["ok"] is False

    def setup2(host):
        # 'x' is too short (must be at least 2 chars: [a-z][a-z0-9-]{1,31})
        host.web_tab("x", "Title", static_dir)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("b", Plugin("b", setup2))])
    assert registry.report[0]["ok"] is False

    def setup3(host):
        # 33-character id: [a-z] + 32 chars = too long (max 32 total)
        host.web_tab("a" * 33, "Title", static_dir)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("c", Plugin("c", setup3))])
    assert registry.report[0]["ok"] is False

    def setup4(host):
        # empty title
        host.web_tab("good-id", "", static_dir)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("d", Plugin("d", setup4))])
    assert registry.report[0]["ok"] is False

    def setup5(host):
        # 41-character title
        host.web_tab("good-id2", "x" * 41, static_dir)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("e", Plugin("e", setup5))])
    assert registry.report[0]["ok"] is False


# ---------------------------------------------------------------------------
# Test 4: static_dir must be an existing directory
# ---------------------------------------------------------------------------

def test_static_dir_must_be_an_existing_directory() -> None:
    """A missing path and a file path both refused."""
    # Missing path
    def setup(host):
        host.web_tab("my-tab", "Title", "/nonexistent/path/xyz")

    registry = plugin_api.load_plugins({}, entry_points=[_ep("a", Plugin("a", setup))])
    assert registry.report[0]["ok"] is False and "my-tab" not in registry.web_tabs

    # File path (not a directory)
    file_path = _make_tmp_dir() / "a-file.txt"
    file_path.write_text("data")

    def setup2(host):
        host.web_tab("my-tab", "Title", file_path)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("b", Plugin("b", setup2))])
    assert registry.report[0]["ok"] is False and "my-tab" not in registry.web_tabs


# ---------------------------------------------------------------------------
# Test 5: non-callable factory or api is refused
# ---------------------------------------------------------------------------

def test_non_callable_factory_or_api_is_refused() -> None:
    """A non-callable factory or api raises PluginError."""
    static_dir = _make_tmp_dir()

    def setup(host):
        host.web_tab("my-tab", "Title", static_dir, api="not_callable")

    registry = plugin_api.load_plugins({}, entry_points=[_ep("a", Plugin("a", setup))])
    assert registry.report[0]["ok"] is False

    def setup2(host):
        host.console_view("my-view", "Title", factory=42)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("b", Plugin("b", setup2))])
    assert registry.report[0]["ok"] is False


# ---------------------------------------------------------------------------
# Test 6: a duplicate tab id is a conflict even if the plugin swallows it
# ---------------------------------------------------------------------------

def test_a_duplicate_tab_id_is_a_conflict_even_if_the_plugin_swallows_it() -> None:
    """Second plugin using the same id: reported failed, first keeps it."""
    static_dir = _make_tmp_dir()

    def setup_first(host):
        host.web_tab("shared", "First", static_dir)

    def setup_second(host):
        try:
            host.web_tab("shared", "Second", static_dir)
        except plugin_api.PluginError:
            pass  # plugin swallows the error

    registry = plugin_api.load_plugins(
        {}, entry_points=[_ep("a", Plugin("a", setup_first)), _ep("b", Plugin("b", setup_second))]
    )
    assert "shared" in registry.web_tabs and registry.web_tabs["shared"].plugin == "a"
    second = next(r for r in registry.report if r["name"] == "b")
    assert second["ok"] is False


# ---------------------------------------------------------------------------
# Test 7: a failing setup leaves no tab, view or section
# ---------------------------------------------------------------------------

def test_a_failing_setup_leaves_no_tab_view_or_section() -> None:
    """Register all three, then raise: registry empty for all three buckets."""
    static_dir = _make_tmp_dir()

    def setup(host):
        host.web_tab("will-fail", "Tab", static_dir)
        host.console_view("will-fail-view", "View", factory=lambda: object())
        host.config_section("will-fail-section", schema={}, defaults={})
        raise RuntimeError("boom")

    registry = plugin_api.load_plugins({}, entry_points=[_ep("bad", Plugin("bad", setup))])
    assert registry.report[0]["ok"] is False and "boom" in registry.report[0]["error"]
    assert "will-fail" not in registry.web_tabs
    assert "will-fail-view" not in registry.console_views
    assert "will-fail-section" not in registry.config_sections


# ---------------------------------------------------------------------------
# Extra test: ordinary values pass through unchanged
# ---------------------------------------------------------------------------

def test_ordinary_values_register_and_persist() -> None:
    """A web tab with title 'Reports', a console view with id 'my-view', and a
    config section 'acme-sync' with schema and defaults holding
    {'path': 'src/app/main.py', 'version': '3.12'}; all three must register
    and the registry must hold those exact values."""
    static_dir = _make_tmp_dir()

    def setup(host):
        host.web_tab("reports", "Reports", static_dir, api=lambda ctx: {})
        host.console_view("my-view", "My View", factory=lambda: object())
        host.config_section(
            "acme-sync",
            schema={"type": "object", "properties": {"path": {"type": "string"}, "version": {"type": "string"}}},
            defaults={"path": "src/app/main.py", "version": "3.12"},
        )

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", Plugin("acme", setup))])
    assert registry.report == [{"name": "acme", "ok": True, "error": ""}]
    # Web tab
    assert "reports" in registry.web_tabs
    assert registry.web_tabs["reports"].title == "Reports"
    assert registry.web_tabs["reports"].static_dir.resolve() == static_dir.resolve()
    # Console view
    assert "my-view" in registry.console_views
    assert registry.console_views["my-view"].title == "My View"
    # Config section
    assert "acme-sync" in registry.config_sections
    cs = registry.config_sections["acme-sync"]
    assert cs.defaults == {"path": "src/app/main.py", "version": "3.12"}


# ---------------------------------------------------------------------------
# Defects found in review of the first version
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("hook", ["web_tab", "console_view", "config_section"])
def test_an_id_with_a_trailing_newline_is_refused(hook) -> None:
    """`$` matches before a final newline; ids go into URLs and paths, so use a full match."""
    static_dir = _make_tmp_dir()

    def setup(host):
        if hook == "web_tab":
            host.web_tab("my-tab\n", "T", static_dir)
        elif hook == "console_view":
            host.console_view("my-view\n", "T", lambda: None)
        else:
            host.config_section("my-section\n", {"type": "object"}, {})

    registry = plugin_api.load_plugins({}, [_ep("p", Plugin("p", setup))])
    assert registry.report[0]["ok"] is False
    assert not (registry.web_tabs or registry.console_views or registry.config_sections)


def test_config_section_schema_and_defaults_must_be_dicts() -> None:
    def setup(host):
        host.config_section("acme", ["not", "a", "schema"], {})

    registry = plugin_api.load_plugins({}, [_ep("p", Plugin("p", setup))])
    assert registry.report[0]["ok"] is False and not registry.config_sections


# ---------------------------------------------------------------------------
# Task 3: Report the hooks in `faraday plugins` and `faraday doctor`
# ---------------------------------------------------------------------------


def test_plugins_json_lists_the_new_hooks_and_keeps_old_keys(monkeypatch) -> None:
    """cmd_plugins JSON gains web_tabs / console_views / config_sections / config_errors;
    old keys (loaded, failed, commands, tools, jobs, checks) are still present."""
    static_dir = _make_tmp_dir()

    def setup(host):
        host.web_tab("my-tab", "My Tab", static_dir)
        host.console_view("my-view", "My View", factory=lambda: object())
        host.config_section(
            "acme-sync",
            schema={"type": "object", "properties": {"port": {"type": "integer"}}},
            defaults={"port": 8080},
        )

    eps = [_ep("acme", Plugin("acme", setup))]
    monkeypatch.setattr(plugin_api, "discover", lambda: eps)
    out = io.StringIO()
    with redirect_stdout(out):
        cli.main(["plugins"])
    report = json.loads(out.getvalue())
    # old keys still present
    assert "loaded" in report and "failed" in report
    assert "commands" in report and "tools" in report
    assert "jobs" in report and "checks" in report
    # new keys filled
    assert report["web_tabs"] == ["my-tab"]
    assert report["console_views"] == ["my-view"]
    assert report["config_sections"] == ["acme-sync"]
    assert report["config_errors"] == []


def test_plugins_json_has_empty_new_keys_when_nothing_registers_them(monkeypatch) -> None:
    """When no plugins register hooks, the new keys are empty lists."""
    monkeypatch.setattr(plugin_api, "discover", lambda: [])
    out = io.StringIO()
    with redirect_stdout(out):
        cli.main(["plugins"])
    report = json.loads(out.getvalue())
    assert report["web_tabs"] == []
    assert report["console_views"] == []
    assert report["config_sections"] == []
    assert report["config_errors"] == []


def _acme_plugin() -> Plugin:
    def setup(host):
        host.config_section(
            "acme",
            schema={"type": "object", "properties": {"port": {"type": "integer"}}, "required": ["port"]},
            defaults={"port": 8080},
        )

    return Plugin("acme", setup)


def test_doctor_flags_an_invalid_plugin_config_value(monkeypatch) -> None:
    """The real loader and the real merge: a wrong-typed user value fails the plugins check."""

    monkeypatch.setattr(plugin_api, "discover", lambda: [_ep("acme", _acme_plugin())])
    ok, detail = doctor.check_plugins({"plugin_config": {"acme": {"port": "abc"}}})
    assert ok is False
    assert "plugin_config.acme.port: expected integer, got string" in detail
    assert doctor.check_plugins({"plugin_config": {"acme": {"port": 9000}}}) == (True, "all plugins loaded")


def test_plugins_command_reports_config_errors_as_json(monkeypatch) -> None:
    import argparse

    monkeypatch.setattr(plugin_api, "discover", lambda: [_ep("acme", _acme_plugin())])
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.cmd_plugins({"plugin_config": {"acme": {"port": "abc"}}}, argparse.Namespace())
    report = json.loads(out.getvalue())
    assert code == 0
    assert report["config_errors"] == ["plugin_config.acme.port: expected integer, got string"]

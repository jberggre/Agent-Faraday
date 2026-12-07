"""Plugin lookups must be lazy: importing core must not load plugins.

Each test here registers a fake pack *after* the core module was imported, so a
module-level ``provided(...)`` captured at import time cannot satisfy it. The
re-entrant test also proves that a pack may ask the host a question while it is
being set up without starting a second load.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from faraday_ops import cli, color, config, plugin_api
from faraday_ops.control import api as control_api
from faraday_ops.control import view as control_view
from faraday_ops.notify import RecordingNotifier

ROOT = Path(__file__).resolve().parent.parent


def test_importing_bootstrap_modules_does_not_call_load_plugins(tmp_path: Path) -> None:
    assert plugin_api.ENTRY_POINT_GROUP == "faraday.plugins"
    script = """
import faraday_ops.plugin_api as plugin_api

def boom(_cfg, entry_points=None):
    raise AssertionError("load_plugins must not run at import time")

plugin_api.load_plugins = boom

import faraday_ops.config
import faraday_ops.color
import faraday_ops.cli
import faraday_ops.tunnel
import faraday_ops.control.api
import faraday_ops.control.view
import faraday_ops.autonomy
import faraday_ops.knowledge
import faraday_ops.probe
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["FARADAY_HOME"] = str(tmp_path / "home")
    env["FARADAY_DATA_DIR"] = str(tmp_path / "data")
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, f"stderr: {result.stderr}"


def test_reentrant_active_during_setup_does_not_recurse_or_drop_plugin(monkeypatch) -> None:
    discovers: list[object] = []
    provided_during_setup: list[object] = []
    demo = object()

    def setup(host):
        provided_during_setup.append(provided_now("other"))
        host.provide("demo_site", demo)

    def provided_now(name):
        return plugin_api.provided(name)

    plugin = plugin_api.Plugin("reentrant", setup)
    entry = SimpleNamespace(name="reentrant", load=lambda: plugin)

    def discover():
        discovers.append(entry)
        return [entry]

    monkeypatch.setattr(plugin_api, "discover", discover)
    plugin_api.set_active(None)

    registry = plugin_api.active()

    assert len(discovers) == 1, "active() must not start a second load"
    assert provided_during_setup == [None]
    assert registry.provides["demo_site"] is demo
    assert registry.report == [{"name": "reentrant", "ok": True, "error": ""}]


def test_config_and_color_attributes_resolve_from_active_registry() -> None:
    class FakeSite:
        CONFIG_SECTION = "shop"
        SITE_DESCRIPTION = "Shop"
        SITE_LABEL = "shop"

    class FakeColor:
        OWN_COLOR_COMMANDS = frozenset({"orders"})

    registry = plugin_api.Registry()
    registry.cli_colors["shop_color"] = FakeColor.OWN_COLOR_COMMANDS
    registry.site_extensions["shop_site"] = plugin_api.SiteExtensionEntry(
        section="shop",
        description="Shop",
        label="shop",
        config_echo=None,
        health_specs=None,
        panels=None,
        gap_weights=None,
        plugin="shop_site",
    )
    plugin_api.set_active(registry)

    assert config.PUBLIC_SECTION == "shop"
    assert config.SITE_DESCRIPTION == "Shop"
    assert config.SITE_LABEL == "shop"
    assert config.PUBLIC_URL_SETTING == "shop.public_url"
    assert color.OWN_COLOR_COMMANDS == frozenset({"orders"})

    plugin_api.set_active(plugin_api.Registry())

    assert config.PUBLIC_SECTION is None
    assert config.SITE_DESCRIPTION == "Site"
    assert config.SITE_LABEL == "site"
    assert config.PUBLIC_URL_SETTING == "the public site URL"
    assert color.OWN_COLOR_COMMANDS == frozenset()


def test_control_api_and_view_use_late_registered_plugins() -> None:
    class FakeSite:
        @staticmethod
        def config_echo(_cfg):
            return {"shop": {"enabled": True}}

    class FakeRevenue:
        @staticmethod
        def report(_cfg):
            return {
                "ok": True,
                "period": "month",
                "books": {},
                "shop": True,
                "gate": None,
                "owner_queue": [],
                "errors": [],
            }

    registry = plugin_api.Registry()
    registry.revenue_providers["shop"] = FakeRevenue
    registry.site_extensions["shop_site"] = plugin_api.SiteExtensionEntry(
        section="shop_site",
        description="Site",
        label="site",
        config_echo=FakeSite.config_echo,
        health_specs=None,
        panels=None,
        gap_weights=None,
        plugin="shop_site",
    )
    plugin_api.set_active(registry)

    summary = control_api.config_summary({})
    assert summary["shop"] == {"enabled": True}

    money = control_view._money({})
    assert money["ok"] is True
    assert money["shop"] is True


def test_autonomy_knowledge_and_probe_install_lazily_per_registry(tmp_path: Path) -> None:
    script = """
import sys
from pathlib import Path

import faraday_ops.plugin_api as plugin_api

base = Path(sys.argv[1])
calls = {}


class Pack:
    def __init__(self, key):
        self.key = key

    def install(self, module):
        calls[self.key] = calls.get(self.key, 0) + 1


def activate(bucket, key, pack):
    registry = plugin_api.Registry()
    getattr(registry, bucket)[key] = pack.install
    plugin_api.set_active(registry)


def use_autonomy(module):
    module.status({})


def use_knowledge(module):
    module.ensure_schema(base / "knowledge.db")


def use_probe(module):
    module.markdown(
        {
            "model": "fake",
            "load": {},
            "json": {"passed": 0, "of": 0, "rate": "0%", "schemas": []},
            "tools": {"passed": 0, "of": 0, "rate": "0%"},
        }
    )


cases = [
    ("faraday_ops.autonomy", "autonomy_extensions", "shop_autonomy", use_autonomy),
    ("faraday_ops.knowledge", "knowledge_extensions", "shop_knowledge", use_knowledge),
    ("faraday_ops.probe", "probe_extensions", "shop_probe", use_probe),
]

for module_name, bucket, key, use in cases:
    first = Pack(key)
    activate(bucket, key, first)
    module = __import__(module_name, fromlist=["*"])
    assert calls.get(key, 0) == 0, f"{module_name} installed at import"
    use(module)
    assert calls.get(key, 0) == 1, f"{module_name} did not install on first use"
    activate(bucket, key, Pack(key))
    use(module)
    assert calls.get(key, 0) == 2, f"{module_name} did not reinstall on a new registry"
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["FARADAY_HOME"] = str(tmp_path / "home")
    env["FARADAY_DATA_DIR"] = str(tmp_path / "data")
    env["FARADAY_GOALS_FILE"] = str(tmp_path / "goals.md")
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, f"stderr: {result.stderr}"


def test_cli_site_and_brief_resolve_lazily_without_breaking_monkeypatch(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    class FakeLedger:
        def __init__(self, _path):
            pass

        def summary(self, _who, *, year, month):
            return {"net": 1, "tax_held_cents": 100}

    class FakeOrders:
        def __init__(self, _path):
            pass

        def open_orders(self, limit):
            return []

        def counts_by_status(self):
            return {"open": 1}

    def fake_money(cents):
        return f"MONEY-{cents}"

    seen: dict[str, object] = {}

    def fake_build_brief(cfg, persona, findings):
        ledger = FakeLedger(config.ledger_path(cfg))
        company = ledger.summary("company", year=2026, month=1)
        seen.update(
            cfg=cfg,
            persona=persona,
            findings=findings,
            tax_held=fake_money(int(company["tax_held_cents"])),
        )
        return "brief text"

    registry = plugin_api.Registry()
    registry.brief_builders["shop"] = fake_build_brief
    plugin_api.set_active(registry)

    monkeypatch.setattr(cli, "run_checks", lambda _specs: [])
    monkeypatch.setattr(cli.config_mod, "health_specs", lambda _cfg: [])

    code = cli.cmd_brief(
        {}, argparse.Namespace(persona="nebula", json=True, send=False)
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["text"] == "brief text"
    assert seen["tax_held"] == "MONEY-100"

    class FakeSupervisor:
        def __init__(self, _cfg, notifier=None):
            self.notifier = notifier

        def supervise_once(self):
            return SimpleNamespace(action="healthy", detail="ok", restarts=0)

        def stop(self):
            pass

    from faraday_ops import paths

    monkeypatch.setattr(cli, "SiteSupervisor", FakeSupervisor)
    monkeypatch.setattr(cli, "build_notifier", lambda _cfg: RecordingNotifier())
    monkeypatch.setattr(cli.config_mod, "site_config", lambda _cfg: object())
    monkeypatch.setattr(paths, "state_file", lambda name, override=None: tmp_path / name)

    assert (
        cli.cmd_supervise(
            {"operator": {"site": {}, "health_interval_s": 60}},
            argparse.Namespace(once=True),
        )
        == 0
    )


LAZY_MODULES = (
    "faraday_ops/config.py",
    "faraday_ops/color.py",
    "faraday_ops/cli.py",
    "faraday_ops/control/api.py",
    "faraday_ops/control/view.py",
    "faraday_ops/autonomy.py",
    "faraday_ops/knowledge.py",
    "faraday_ops/probe.py",
)


def _calls_provided(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        func = child.func
        if isinstance(func, ast.Name) and func.id == "provided":
            return True
        if isinstance(func, ast.Attribute) and func.attr == "provided":
            return True
    return False


def test_no_import_time_provided_in_c16a_modules() -> None:
    offenders: list[str] = []
    for relative in LAZY_MODULES:
        tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if _calls_provided(node):
                offenders.append(relative)
                break
    assert offenders == []

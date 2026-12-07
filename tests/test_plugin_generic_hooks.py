"""Generic plugin hooks replace every remaining private provided() lookup (C22).

Each private module that core used to find through ``provided("shop_...")`` or
``provides.get(...)`` now registers through a named hook. These tests prove the
hooks record under the plugin's name, that two plugins can each extend the same
surface, that nothing is loaded at import time, and that the module-level
attributes existing tests monkeypatch still win.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from faraday_ops import plugin_api
from faraday_ops.plugin_api import Plugin

ROOT = Path(__file__).resolve().parents[1]

BUCKETS = (
    "cli_colors",
    "site_supervisors",
    "brief_builders",
    "cli_groups",
    "research_backends",
    "work_sources",
    "orders_providers",
    "revenue_providers",
    "autonomy_extensions",
    "knowledge_extensions",
    "probe_extensions",
)


def _ep(name, plugin):
    return SimpleNamespace(name=name, load=lambda: plugin)


def _use(registry):
    plugin_api.set_active(registry)
    return registry


def teardown_function():
    plugin_api.set_active(None)


class _Class:
    pass


def _register_everything(host):
    host.cli_colors(frozenset({"orders"}))
    host.site_supervisor(_Class)
    host.brief_builder(lambda **_kwargs: "brief")
    host.cli_group(lambda _sub, _commands: None, order_after={"zzz": "help"})
    host.research_backend(SimpleNamespace(name="research"))
    host.work_source(SimpleNamespace(name="work"))
    host.orders_provider(SimpleNamespace(name="orders"))
    host.revenue_provider(SimpleNamespace(name="revenue"))
    host.autonomy_extension(lambda _module: None)
    host.knowledge_extension(lambda _module: None)
    host.probe_extension(lambda _module: None)


def test_every_generic_hook_registers_under_its_plugin() -> None:
    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", Plugin("acme", _register_everything))])

    assert registry.report == [{"name": "acme", "ok": True, "error": ""}]
    for bucket in BUCKETS:
        assert "acme" in getattr(registry, bucket), bucket
    assert registry.cli_colors["acme"] == frozenset({"orders"})
    assert registry.cli_groups["acme"].order_after == {"zzz": "help"}


def test_faraday_plugins_lists_every_generic_hook(monkeypatch, capsys) -> None:
    monkeypatch.setattr(plugin_api, "discover", lambda: [_ep("acme", Plugin("acme", _register_everything))])
    from faraday_ops import cli

    assert cli.cmd_plugins({}, argparse.Namespace()) == 0
    payload = json.loads(capsys.readouterr().out)
    for bucket in BUCKETS:
        assert bucket in payload, bucket
        assert "acme" in payload[bucket], bucket


def test_two_autonomy_extensions_install_without_key_clashes(monkeypatch) -> None:
    from faraday_ops import autonomy

    calls: list[str] = []

    def _install(name):
        def install(_module):
            calls.append(name)
        return install

    def setup_print3d(host):
        host.autonomy_extension(_install("print3d"))

    def setup_prickly(host):
        host.autonomy_extension(_install("prickly"))

    registry = plugin_api.load_plugins(
        {},
        entry_points=[
            _ep("print3d", Plugin("print3d", setup_print3d)),
            _ep("prickly", Plugin("prickly", setup_prickly)),
        ],
    )
    assert set(registry.autonomy_extensions) == {"print3d", "prickly"}

    monkeypatch.setattr(autonomy, "_installed_registry", None)
    _use(registry)
    autonomy._ensure_extensions()
    assert calls == ["print3d", "prickly"]
    autonomy._ensure_extensions()
    assert calls == ["print3d", "prickly"]

    _use(plugin_api.Registry())
    autonomy._ensure_extensions()
    assert calls == ["print3d", "prickly"]


def test_cli_colors_are_the_union_of_registered_sets() -> None:
    from faraday_ops import color

    registry = plugin_api.Registry()
    registry.cli_colors["a"] = frozenset({"orders"})
    registry.cli_colors["b"] = frozenset({"quote"})
    _use(registry)

    assert color._own_color_commands() == frozenset({"orders", "quote"})


def test_importing_core_modules_never_loads_plugins(tmp_path: Path) -> None:
    script = """
import faraday_ops.plugin_api as plugin_api


def boom(*_a, **_k):
    raise AssertionError("load_plugins must not run at import time")


plugin_api.load_plugins = boom
plugin_api.set_active(None)

import faraday_ops.color
import faraday_ops.cli
import faraday_ops.daemon
import faraday_ops.initiative
import faraday_ops.sprint
import faraday_ops.work_queue
import faraday_ops.worker
import faraday_ops.workbench.site_hub
import faraday_ops.control.view
import faraday_ops.autonomy
import faraday_ops.knowledge
import faraday_ops.probe
import faraday_ops.improve.research_stage

# Prove the hooks are wired: registering a plugin must reach the core modules.
from faraday_ops import autonomy, color, control, daemon, initiative, knowledge, paths, probe, sprint, work_queue, worker
from faraday_ops.workbench import site_hub
from faraday_ops.improve import research_stage
from types import SimpleNamespace


class _Sup:
    def __init__(self, _cfg, notifier=None):
        pass

    def supervise_once(self):
        from types import SimpleNamespace
        return SimpleNamespace(action="healthy", detail="ok", restarts=0)

    def stop(self):
        pass


class _Book:
    pass


class _Cat:
    def index(self, _cfg):
        return []

    def candidates(self, *_a, **_k):
        return []


class _Rev:
    def report(self, _cfg):
        return {"available": False}


class _Res:
    def search(self, *_a, **_k):
        return []


reg = plugin_api.Registry()
reg.cli_colors["p"] = frozenset({"orders"})
reg.site_supervisors["p"] = _Sup
reg.brief_builders["p"] = lambda **_k: "brief"
reg.cli_groups["p"] = plugin_api.CliGroupEntry(lambda _s, _c: None, {}, "p")
reg.research_backends["p"] = _Res()
reg.work_sources["p"] = _Cat()
reg.orders_providers["p"] = _Book()
reg.revenue_providers["p"] = _Rev()
reg.autonomy_extensions["p"] = lambda _m: None
reg.knowledge_extensions["p"] = lambda _m: None
reg.probe_extensions["p"] = lambda _m: None
plugin_api.set_active(reg)

assert color._own_color_commands() == frozenset({"orders"}), "cli_colors hook not wired"
assert daemon._research() is not None, "research_backends hook not wired"
assert initiative._research() is not None, "research_backends hook not wired"
assert sprint._research() is not None, "research_backends hook not wired"
assert work_queue._research() is not None, "research_backends hook not wired"
assert worker._research() is not None, "research_backends hook not wired"
assert research_stage.research is not None, "research_stage importable"
assert work_queue._orders() is not None, "orders_providers hook not wired"
assert worker._orders() is not None, "orders_providers hook not wired"
assert site_hub._orders() is not None, "orders_providers hook not wired"
assert worker._catalogue() is not None, "work_sources hook not wired"
assert work_queue._margins() is not None, "work_sources hook not wired"
assert work_queue._shop() is not None, "work_sources hook not wired"
assert worker._shop() is not None, "work_sources hook not wired"

# site_supervisors hook reaches cli.cmd_supervise
import argparse
from faraday_ops import cli
from faraday_ops.notify import RecordingNotifier

cli.SiteSupervisor = None
cli.build_notifier = lambda _cfg: RecordingNotifier()
cli.config_mod.site_config = lambda _cfg: object()
paths.state_file = lambda name, override=None: __import__("pathlib").Path("/tmp") / name
assert cli.cmd_supervise({"operator": {"site": {}, "health_interval_s": 60}}, argparse.Namespace(once=True)) == 0

# brief_builders hook reaches cli.cmd_brief
cli.run_checks = lambda _specs: []
cli.config_mod.health_specs = lambda _cfg: []
cli.config_mod.ledger_path = lambda _cfg: "/tmp/ledger"
cli.config_mod.order_book_path = lambda _cfg: "/tmp/orders"
assert cli.cmd_brief({}, argparse.Namespace(persona="owner", json=False)) == 0

# cli_groups hook reaches build_parser
parser = cli.build_parser()
assert "plugins" in parser._subparsers._group_actions[0].choices

# revenue_providers hook reaches control.view
view = control.view
view._slow = lambda key, ttl, fn: (fn(), __import__("datetime").datetime.now(__import__("datetime").UTC), False)
view.config_mod.site_config_or_none = lambda _cfg: None
assert view._build({"operator": {"site": {}}}) is not None

# autonomy/knowledge/probe extension hooks install on first use
autonomy._ensure_extensions()
knowledge._ensure_extensions()
probe._ensure_extensions()

print("ok")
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
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ok" in result.stdout


def test_monkeypatched_module_attributes_beat_registered_hooks(monkeypatch) -> None:
    from faraday_ops import daemon, initiative, sprint, work_queue, worker
    from faraday_ops.workbench import site_hub

    backend = SimpleNamespace(name="backend")
    work = SimpleNamespace(name="work", index=lambda _cfg: [], candidates=lambda *_a, **_k: [])
    orders = SimpleNamespace(name="orders", OrderBook=object)

    registry = plugin_api.Registry()
    registry.research_backends["p"] = backend
    registry.work_sources["p"] = work
    registry.orders_providers["p"] = orders
    _use(registry)

    sentinel = object()
    for module in (daemon, initiative, sprint, work_queue, worker):
        monkeypatch.setattr(module, "research_mod", sentinel, raising=False)
        assert module._research() is sentinel, module.__name__

    monkeypatch.setattr(work_queue, "margins_mod", sentinel, raising=False)
    assert work_queue._margins() is sentinel
    monkeypatch.setattr(work_queue, "orders_mod", sentinel, raising=False)
    assert work_queue._orders() is sentinel
    monkeypatch.setattr(worker, "catalogue_mod", sentinel, raising=False)
    assert worker._catalogue() is sentinel
    monkeypatch.setattr(worker, "orders_mod", sentinel, raising=False)
    assert worker._orders() is sentinel
    monkeypatch.setattr(site_hub, "_orders_mod", sentinel, raising=False)
    assert site_hub._orders() is sentinel

    for module in (daemon, initiative, sprint, work_queue, worker):
        monkeypatch.setattr(module, "research_mod", None, raising=False)
    assert daemon._research() is backend
    assert initiative._research() is backend
    assert sprint._research() is backend
    assert work_queue._research() is backend
    assert worker._research() is backend

    monkeypatch.setattr(work_queue, "orders_mod", None, raising=False)
    monkeypatch.setattr(worker, "orders_mod", None, raising=False)
    monkeypatch.setattr(site_hub, "_orders_mod", None, raising=False)
    assert work_queue._orders() is orders
    assert worker._orders() is orders
    assert site_hub._orders() is orders

    monkeypatch.setattr(worker, "catalogue_mod", None, raising=False)
    assert worker._catalogue() is work


def test_cli_site_supervisor_monkeypatch_beats_registered_supervisor(monkeypatch, tmp_path: Path) -> None:
    from faraday_ops import cli, paths
    from faraday_ops.notify import RecordingNotifier

    built: list[str] = []

    class Registered:
        def __init__(self, *_a, **_k):
            built.append("registered")

    class FakeSupervisor:
        def __init__(self, _cfg, notifier=None):
            self.notifier = notifier

        def supervise_once(self):
            return SimpleNamespace(action="healthy", detail="ok", restarts=0)

        def stop(self):
            pass

    registry = plugin_api.Registry()
    registry.site_supervisors["p"] = Registered
    _use(registry)

    monkeypatch.setattr(cli, "SiteSupervisor", FakeSupervisor)
    monkeypatch.setattr(cli, "build_notifier", lambda _cfg: RecordingNotifier())
    monkeypatch.setattr(cli.config_mod, "site_config", lambda _cfg: object())
    monkeypatch.setattr(paths, "state_file", lambda name, override=None: tmp_path / name)

    code = cli.cmd_supervise(
        {"operator": {"site": {}, "health_interval_s": 60}},
        argparse.Namespace(once=True),
    )

    assert code == 0
    assert built == []


def test_cli_group_and_host_cli_same_name_do_not_false_clash(monkeypatch) -> None:
    import io
    import json as json_mod
    from contextlib import redirect_stdout
    from faraday_ops import cli

    def setup(host: plugin_api.PluginHost) -> None:
        host.cli("cad", "run cad", lambda argv: 0)
        host.cli_group(
            lambda sub, cmds: (sub.add_parser("cad"), cmds.__setitem__("cad", lambda c, a: 0)),
            order_after={"cad": "doctor"},
        )

    ep = SimpleNamespace(name="p3d", load=lambda: plugin_api.Plugin("p3d", setup))
    monkeypatch.setattr(plugin_api, "discover", lambda: [ep])
    saved_cmds = dict(cli._COMMANDS)
    plugin_api.set_active(None)
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            rc = cli.main(["plugins"])
        assert rc == 0
        payload = json_mod.loads(buf.getvalue())
        assert payload["ok"] is True, payload
        assert payload["failed"] == []
    finally:
        cli._COMMANDS.clear()
        cli._COMMANDS.update(saved_cmds)
        plugin_api.set_active(None)

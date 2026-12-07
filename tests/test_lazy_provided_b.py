"""Import-time plugin lookups must be lazy (B)."""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _restore_sys_modules():
    saved = {
        k: v
        for k, v in sys.modules.items()
        if k == "faraday_ops"
        or k.startswith("faraday_ops.")
        or k == "mcp_servers"
        or k.startswith("mcp_servers.")
    }
    try:
        yield
    finally:
        for k in list(sys.modules):
            if (
                k == "faraday_ops"
                or k.startswith("faraday_ops.")
                or k == "mcp_servers"
                or k.startswith("mcp_servers.")
            ) and k not in saved:
                sys.modules.pop(k, None)
        sys.modules.update(saved)
        saved["faraday_ops.plugin_api"].set_active(None) if "faraday_ops.plugin_api" in saved else None


def _fresh():
    for name in list(sys.modules):
        if name == "faraday_ops" or name.startswith("faraday_ops."):
            sys.modules.pop(name, None)
        if name == "mcp_servers" or name.startswith("mcp_servers."):
            sys.modules.pop(name, None)
    from faraday_ops import plugin_api
    plugin_api.set_active(None)
    return plugin_api


def test_importing_worker_and_daemon_modules_does_not_load_plugins():
    code = r"""
import sys
from faraday_ops import plugin_api

def boom(*a, **k):
    raise AssertionError("load_plugins called during import")

plugin_api.load_plugins = boom
plugin_api.set_active(None)
for name in list(sys.modules):
    if name.startswith('faraday_ops.') or name.startswith('mcp_servers.'):
        sys.modules.pop(name, None)

import faraday_ops.daemon
import faraday_ops.initiative
import faraday_ops.sprint
import faraday_ops.work_queue
import faraday_ops.worker
import faraday_ops.workbench.site_hub
import mcp_servers.verifier_gate
print('ok')
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    res = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "ok" in res.stdout


def test_no_module_level_provided_calls_remain_in_core():
    offenders = []
    for root in [REPO / "faraday_ops", REPO / "mcp_servers"]:
        for path in root.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

            def scan_statements(statements, where):
                for stmt in statements:
                    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        continue
                    if isinstance(stmt, ast.ClassDef):
                        scan_statements(stmt.body, f"class {stmt.name}")
                        continue
                    stack = [stmt]
                    while stack:
                        n = stack.pop()
                        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                            continue
                        if isinstance(n, ast.Call):
                            func = n.func
                            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
                            if name == "provided":
                                offenders.append(f"{path.relative_to(REPO)}:{getattr(n,'lineno','?')}:{where}")
                        stack.extend(ast.iter_child_nodes(n))

            scan_statements(tree.body, "module")
    assert offenders == [], "module/class-level provided() calls remain:\n" + "\n".join(offenders)


def test_daemon_initiative_and_sprint_see_late_registered_research_plugin(monkeypatch, tmp_path):
    plugin_api = _fresh()
    plugin_api.set_active(plugin_api.Registry())
    from faraday_ops import daemon, initiative, sprint, config as config_mod

    calls = {}

    class FakeResearch:
        def enabled(self, cfg):
            return True

        def dossier(self, cfg, subject, now=None):
            calls["subject"] = subject
            return {"ok": True, "status": "ok", "sources": [{"url": "x"}], "brief": "/tmp/brief.md"}

        def summary(self, brief):
            return "summary:" + str(brief.get("status"))

        def brief_text(self, cfg, subject):
            return f"brief for {subject}"

    fake = FakeResearch()
    reg = plugin_api.Registry()
    reg.research_backends["p"] = fake
    plugin_api.set_active(reg)

    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    cfg = config_mod.load()
    now = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)

    # daemon resolves late-registered research
    monkeypatch.setattr(daemon, "research_mod", None, raising=False)
    result = daemon.handle_command(cfg, {"command": "research", "argument": "Sparky bobblehead"}, now=now)
    assert result["ok"] is True
    assert "summary" in result["reply"]
    assert calls["subject"] == "Sparky bobblehead"

    # initiative resolves late-registered research
    monkeypatch.setattr(initiative, "research_mod", None, raising=False)
    rec = initiative.record(cfg, kind="research", goal="g", title="Research PETG", subject="PETG", now=now)
    out = initiative.execute(cfg, rec["action"]["id"], now=now)
    assert out["ok"] is True
    assert calls["subject"] == "PETG"

    # sprint resolves late-registered research
    monkeypatch.setattr(sprint, "research_mod", None, raising=False)
    prompt = sprint.prompt_for({"title": "t", "goal": "g", "detail": "d", "payload": {"subject": "PETG"}}, cfg)
    assert "brief for PETG" in prompt

    # explicit monkeypatching of module.research_mod still honoured
    monkeypatch.setattr(daemon, "research_mod", fake, raising=False)
    plugin_api.set_active(plugin_api.Registry())
    result2 = daemon.handle_command(cfg, {"command": "research", "argument": "Sparky bobblehead"}, now=now)
    assert result2["ok"] is True


def test_work_queue_and_worker_see_late_registered_plugins(monkeypatch, tmp_path):
    plugin_api = _fresh()
    plugin_api.set_active(plugin_api.Registry())
    from faraday_ops import work_queue, worker, config as config_mod

    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    cfg = config_mod.load()
    now = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)

    calls = {"candidates": 0, "handled": 0, "index": 0}

    class FakeShopJobs:
        HANDLERS = {"fake_job": lambda cfg, job: calls.__setitem__("handled", calls["handled"] + 1) or {"action": "fake", "ok": True, "detail": "done"}}
        ALIASES = {"_fake_job": HANDLERS["fake_job"]}

        def candidates(self, cfg, **kw):
            calls["candidates"] += 1
            return [{"id": "fake:1", "kind": "fake_job", "class": "analyse", "title": "fake", "value": 1, "age_hours": 0, "payload": {}, "tier": 4, "source": "fake", "hygiene": "test", "eligible": True, "needs_model": False, "score": 1.0, "score_terms": {}, "goal": "", "detail": "", "agent": "", "task": ""}]

        def install(self, module):
            module.fake_installed = True

    class FakeCatalogue:
        def index(self, cfg):
            calls["index"] += 1
            return [{"id": "d1"}]

    reg = plugin_api.Registry()
    reg.work_sources["shop"] = FakeShopJobs()
    reg.work_sources["catalogue"] = FakeCatalogue()
    plugin_api.set_active(reg)

    monkeypatch.setattr(work_queue, "_shop_jobs", None, raising=False)
    monkeypatch.setattr(work_queue, "_shop_installed_for", None, raising=False)
    monkeypatch.setattr(worker, "_shop_jobs", None, raising=False)
    monkeypatch.setattr(worker, "_shop_installed_for", None, raising=False)
    monkeypatch.setattr(worker, "catalogue_mod", None, raising=False)

    plan = work_queue.queue(cfg, now=now)
    assert any(job["id"] == "fake:1" for job in plan["jobs"])
    assert calls["candidates"] >= 1

    assert callable(getattr(worker, "_fake_job"))
    handlers = worker._handlers()
    assert "fake_job" in handlers

    out = worker.overnight(cfg, path=tmp_path / "data" / "autonomy.jsonl", since=datetime(2026, 11, 24, 0, 0, tzinfo=UTC))
    assert out["designs"] == 1
    assert calls["index"] >= 1

    sentinel = object()
    monkeypatch.setattr(work_queue, "margins_mod", sentinel, raising=False)
    monkeypatch.setattr(work_queue, "research_mod", sentinel, raising=False)
    assert work_queue.margins_mod is sentinel
    assert work_queue.research_mod is sentinel


def test_site_hub_collect_orders_uses_provided_orders(monkeypatch, tmp_path):
    plugin_api = _fresh()
    from faraday_ops.workbench import site_hub
    from faraday_ops import config as config_mod

    class FakeBook:
        def __init__(self, *a, **k):
            pass

        def counts_by_status(self):
            return {}

        def open_orders(self):
            return []

        def all_orders(self):
            return []

        def time_to_ship(self):
            return None

    class FakeOrders:
        OrderBook = FakeBook

    reg = plugin_api.Registry()
    reg.orders_providers["p"] = FakeOrders()
    plugin_api.set_active(reg)

    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(site_hub, "_orders_mod", None, raising=False)
    cfg = config_mod.load()
    book_path = tmp_path / "data" / "orders.jsonl"
    book_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config_mod, "order_book_path", lambda cfg: book_path)

    got = site_hub._collect_orders(cfg)
    assert got != {"available": False, "counts": {}, "open_count": 0, "time_to_ship_hours": None, "recent": [], "detail": "orders module not included"}
    assert got.get("available") is True

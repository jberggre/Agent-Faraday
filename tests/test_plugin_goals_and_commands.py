"""Plugin goal sources and REPL commands (C8)."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from faraday_ops import goals, plugin_api, repl
from faraday_ops.plugin_api import Plugin


def _ep(name, plugin):
    def load():
        return plugin
    return SimpleNamespace(name=name, load=load)


def _use(registry):
    plugin_api.set_active(registry)
    return registry


def teardown_function():
    plugin_api.set_active(None)


def test_plugin_goal_source_is_measured(tmp_path):
    def measure(cfg, metric, moment, graph=None, book=None):
        return {"measured": True, "value": 3.0, "reason": f"{metric}=3"}

    def setup(host):
        host.goal_source("demo", measure, agent=("architect", "design_review"))

    registry = plugin_api.load_plugins({}, entry_points=[_ep("p", Plugin("p", setup))])
    _use(registry)

    text = "## Demo\n- metric: widgets\n- target: 0\n- source: demo\n"
    parsed = goals.parse(text, path="g.md")
    # source is accepted (not warned as unknown) and goal is scorable
    assert parsed.goals[0].source == "demo"
    assert parsed.goals[0].scorable is True
    assert not any("unknown source" in w["message"] for w in parsed.warnings)

    path = tmp_path / "g.md"
    path.write_text(text, encoding="utf-8")
    report = goals.status({"models": {"roster": {}}, "daemon": {}}, path=path)
    row = report["goals"][0]
    assert row["measurement"] == {"measured": True, "value": 3.0, "reason": "widgets=3"}
    assert row["met"] is False

    produced = goals.jobs(
        {"models": {"roster": {}}, "daemon": {}},
        parsed,
        status_report=report,
    )
    assert len(produced) == 1
    assert produced[0]["source"] == "demo"
    assert produced[0]["agent"] == "architect"
    assert produced[0]["task"] == "design_review"


def test_core_goal_sources():
    plugin_api.set_active(plugin_api.Registry())
    try:
        parsed_orders = goals.parse("## O\n- metric: x\n- target: 0\n- source: orders\n", path="g.md")
        assert parsed_orders.goals[0].scorable is False
        assert any("unknown source" in w["message"] for w in parsed_orders.warnings)

        parsed_gate = goals.parse("## G\n- metric: x\n- target: 0\n- source: gate\n", path="g.md")
        assert parsed_gate.goals[0].scorable is False
        assert any("unknown source" in w["message"] for w in parsed_gate.warnings)

        # core sources remain
        for src in ("sites", "bench", "release"):
            parsed = goals.parse(f"## S\n- metric: m\n- target: 0\n- source: {src}\n", path="g.md")
            assert parsed.goals[0].source == src
            assert parsed.goals[0].scorable is True
    finally:
        plugin_api.set_active(None)


def test_repl_runs_a_plugin_command():
    def setup(host):
        host.cli("demo", "demo cmd", lambda argv: (seen.extend(argv), 0)[1])

    seen = []
    registry = plugin_api.load_plugins({}, entry_points=[_ep("p", Plugin("p", setup))])
    _use(registry)

    state = repl.ReplState(cfg={"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}})
    result = repl._handle(state, "/demo a b")
    assert result["ok"] is True
    assert seen == ["a", "b"]

    unknown = repl._handle(state, "/nosuch")
    assert unknown["ok"] is False
    assert "unknown command" in unknown["output"].lower()


def test_repl_has_no_cad_command():
    plugin_api.set_active(plugin_api.Registry())
    try:
        state = repl.ReplState(cfg={"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}})
        result = repl._handle(state, "/cad")
        assert result["ok"] is False
        assert "unknown command" in result["output"].lower()
    finally:
        plugin_api.set_active(None)


def test_goal_source_with_graph_false_calls_three_args():
    """with_graph=False (default) calls measure(cfg, metric, moment) with 3 args."""
    calls = []
    
    def measure(cfg, metric, moment):
        calls.append(("3-arg", cfg, metric, moment))
        return {"measured": True, "value": 1.0, "reason": "ok"}
    
    def setup(host):
        host.goal_source("three_arg", measure, agent=None)
    
    registry = plugin_api.load_plugins({}, entry_points=[_ep("p", Plugin("p", setup))])
    _use(registry)
    
    result = goals._measure({}, "test_metric", "three_arg")
    assert result["measured"] is True
    assert len(calls) == 1
    assert calls[0][0] == "3-arg"


def test_goal_source_with_graph_true_calls_five_args():
    """with_graph=True calls measure(cfg, metric, moment, graph, book) with 5 args."""
    calls = []
    
    def measure(cfg, metric, moment, graph, book):
        calls.append(("5-arg", cfg, metric, moment, graph, book))
        return {"measured": True, "value": 2.0, "reason": "ok"}
    
    def setup(host):
        host.goal_source("five_arg", measure, agent=None, with_graph=True)
    
    registry = plugin_api.load_plugins({}, entry_points=[_ep("p", Plugin("p", setup))])
    _use(registry)
    
    result = goals._measure({}, "test_metric", "five_arg")
    assert result["measured"] is True
    assert len(calls) == 1
    assert calls[0][0] == "5-arg"


def test_goal_source_with_graph_true_does_not_swallow_internal_typeerror():
    """An internal TypeError raised inside a with_graph=True measure function propagates directly."""
    def measure(cfg, metric, moment, graph, book):
        raise TypeError("internal bug in plugin")

    def setup(host):
        host.goal_source("buggy", measure, agent=None, with_graph=True)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("p", Plugin("p", setup))])
    _use(registry)

    with pytest.raises(TypeError, match="internal bug in plugin"):
        goals._measure({}, "test_metric", "buggy")


def test_goal_source_with_graph_true_catches_expected_runtime_errors():
    """Expected ValueError/OSError/sqlite3.Error in with_graph=True sources still produce unmeasured dicts."""
    def measure(cfg, metric, moment, graph, book):
        raise ValueError("bad metric input")

    def setup(host):
        host.goal_source("failing", measure, agent=None, with_graph=True)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("p", Plugin("p", setup))])
    _use(registry)

    result = goals._measure({}, "test_metric", "failing")
    assert result["measured"] is False
    assert "bad metric input" in result["reason"]


def test_public_gap_function():
    """goals.gap is public and returns expected structure."""
    result = goals.gap("test_metric", "test_source")
    assert isinstance(result, dict)
    assert result["measured"] is False
    assert result["value"] is None
    assert "test_source" in result["reason"]
    assert "test_metric" in result["reason"]


def test_public_knowledge_rows_function(tmp_path: Path, monkeypatch):
    """goals.knowledge_rows queries the knowledge database and returns rows."""
    db_path = tmp_path / "knowledge.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE items (name TEXT)")
        conn.execute("INSERT INTO items VALUES ('ok')")
        conn.commit()
    monkeypatch.setattr("faraday_ops.knowledge.resolve_db_path", lambda: db_path)

    rows = goals.knowledge_rows("SELECT name FROM items")
    assert rows is not None
    assert [row["name"] for row in rows] == ["ok"]

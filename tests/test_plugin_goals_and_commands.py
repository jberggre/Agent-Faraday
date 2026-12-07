"""Plugin goal sources and REPL commands (C8)."""
from __future__ import annotations

from types import SimpleNamespace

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

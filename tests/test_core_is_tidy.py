"""Core stays tidy: no dead ledger measure, no guard-dodging test words.

These tests pin the C15 cleanup:
- a plugin goal source named "ledger" must be reachable through goals._measure
- goals has no _measure_ledger or UNEXPLAINED_CATEGORIES leftovers
- the improve scan skips goals whose source is not in _OFFLINE_GOAL_SOURCES
- no test file writes guarded 3D-printing words in pieces to dodge the guard
"""
from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path

import pytest

from faraday_ops import config as config_mod
from faraday_ops import goals, plugin_api
from faraday_ops.improve import scan as scan_mod
from tests.test_public_is_default import TERMS

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    monkeypatch.setenv("FARADAY_GOALS_FILE", str(tmp_path / "goals.md"))


def _fake_ledger_measure(cfg, metric, moment, graph=None, book=None):
    return {"measured": True, "value": 7.0, "reason": "demo"}


def _install_fake_ledger_source():
    """Register a fake plugin goal source named 'ledger' and return the registry.

    PluginHost.stage() only fills host.staged; load_plugins() copies staged into
    the registry. Mirror that copy so plugin_api.active() sees the source.
    """
    registry = plugin_api.Registry()
    host = plugin_api.PluginHost("fake-ledger", registry)
    host.goal_source("ledger", _fake_ledger_measure)
    registry.goal_sources.update(host.staged["goal_sources"])
    plugin_api.set_active(registry)
    return registry


def test_a_plugin_goal_source_named_ledger_is_reached():
    _install_fake_ledger_source()
    try:
        result = goals._measure({}, "demo_metric", "ledger")
        assert result == {"measured": True, "value": 7.0, "reason": "demo"}
    finally:
        plugin_api.set_active(None)


def test_goals_has_no_ledger_leftovers():
    assert not hasattr(goals, "_measure_ledger")
    assert not hasattr(goals, "UNEXPLAINED_CATEGORIES")
    assert "ledger" not in goals._MEASURES


def _write_goals_file(tmp_path, monkeypatch, *, source: str, metric: str = "demo_metric"):
    path = tmp_path / "goals.md"
    body = (
        "## Company — one demo goal\n"
        f"- metric: {metric}\n"
        "- target: 1\n"
        f"- source: {source}\n"
        "- weight: 1\n"
    )
    path.write_text(body, encoding="utf-8")
    monkeypatch.setenv("FARADAY_GOALS_FILE", str(path))
    return config_mod.load()


def test_the_scan_takes_no_measure_for_a_plugin_goal_source(tmp_path, monkeypatch):
    _install_fake_ledger_source()
    try:
        cfg = _write_goals_file(tmp_path, monkeypatch, source="ledger")
        opportunities: list = []
        problems: list = []
        skipped: list = []
        scan_mod._read_goals(cfg, {"path": str(tmp_path), "weight": 1.0, "local_only": False}, datetime.now(UTC), opportunities, problems, skipped)
        assert len(skipped) == 1
        assert "needs a measure this scan does not take" in skipped[0]["reason"]
    finally:
        plugin_api.set_active(None)


def test_the_scan_still_measures_a_release_goal(tmp_path, monkeypatch):
    checklist = tmp_path / "CHECKLIST.md"
    checklist.write_text("- [ ] one open item\n- [x] one done item\n", encoding="utf-8")
    cfg = _write_goals_file(tmp_path, monkeypatch, source="release", metric="release_items_open")
    cfg.setdefault("daemon", {})["release_checklist"] = str(checklist)
    opportunities: list = []
    problems: list = []
    skipped: list = []
    scan_mod._read_goals(cfg, {"path": str(tmp_path), "weight": 1.0, "local_only": False}, datetime.now(UTC), opportunities, problems, skipped)
    assert skipped == []


def _string_parts(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _string_parts(node.left)
        right = _string_parts(node.right)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.JoinedStr):
        parts = [_string_parts(v) for v in node.values if isinstance(v, ast.Constant)]
        if len(parts) == len(node.values) and all(p is not None for p in parts):
            return "".join(p for p in parts if p is not None)
    return None


def test_no_test_writes_a_guarded_word_in_pieces():
    tests_dir = ROOT / "tests"
    self_name = Path(__file__).name
    offenders: list[str] = []
    for path in sorted(tests_dir.glob("*.py")):
        if path.name == self_name:
            continue
        text = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.BinOp, ast.JoinedStr)):
                joined = _string_parts(node)
                if joined and TERMS.search(joined):
                    offenders.append(f"{path.name}:{node.lineno}: {joined!r}")
    assert offenders == [], "guarded words written in pieces:\n" + "\n".join(offenders)
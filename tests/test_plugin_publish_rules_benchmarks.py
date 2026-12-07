"""C14: plugin publish hooks, rule categories, benchmark tasks from plugin folders."""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from faraday_ops import benchmark, knowledge, plugin_api, reflect
from faraday_ops.plugin_api import Plugin
from mcp_servers import verifier_gate as vg


def _ep(name, plugin):
    def load():
        return plugin
    return SimpleNamespace(name=name, load=load)


def _make_plugin(name, setup_fn):
    return Plugin(name, setup_fn)


# ---------------------------------------------------------------------------
# Publish hook tests
# ---------------------------------------------------------------------------

def test_a_plugin_publish_hook_names_the_artifacts_of_a_verified_answer(tmp_path, monkeypatch):
    exports_dir = tmp_path / "exports"
    exports_dir.mkdir()
    monkeypatch.setenv("FARADAY_EXPORTS", str(exports_dir))

    called_with = []

    def check_fn(path, code):
        from mcp_servers.verifier_gate import Check
        return [Check(tool="demo", ran=True, ok=True, output="pass")]

    def pub(artifact_id):
        called_with.append(artifact_id)
        return {"model": "/x/a.demo"}

    def setup(host):
        host.verifier("demolang", ".demo", check_fn, publish=pub)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("demolang", _make_plugin("demolang", setup))])
    assert all(r["ok"] for r in registry.report)
    plugin_api.set_active(registry)
    try:
        result = vg.verify_artifact("x", "demolang", db_path=tmp_path / "k.db")
        assert result["verified"] is True
        assert result["artifacts"] == {"model": "/x/a.demo"}
        assert len(called_with) == 1
    finally:
        plugin_api.set_active(None)


def test_a_plugin_language_without_a_publish_hook_gets_its_code_written_like_a_core_one(tmp_path, monkeypatch):
    exports_dir = tmp_path / "exports"
    exports_dir.mkdir()
    monkeypatch.setenv("FARADAY_EXPORTS", str(exports_dir))

    def check_fn(path, code):
        from mcp_servers.verifier_gate import Check
        return [Check(tool="demo", ran=True, ok=True, output="pass")]

    def setup(host):
        host.verifier("demolang", ".demo", check_fn)  # no publish

    registry = plugin_api.load_plugins({}, entry_points=[_ep("demolang", _make_plugin("demolang", setup))])
    assert all(r["ok"] for r in registry.report)
    plugin_api.set_active(registry)
    try:
        result = vg.verify_artifact("hello", "demolang", db_path=tmp_path / "k.db")
        assert result["verified"] is True
        arts = result["artifacts"]
        assert "code" in arts
        code_path = Path(arts["code"])
        assert code_path.suffix == ".demo"
        assert code_path.read_text(encoding="utf-8") == "hello"
    finally:
        plugin_api.set_active(None)


def test_a_publish_hook_that_raises_is_an_error_string_not_a_pass_or_a_crash(tmp_path, monkeypatch):
    exports_dir = tmp_path / "exports"
    exports_dir.mkdir()
    monkeypatch.setenv("FARADAY_EXPORTS", str(exports_dir))

    def check_fn(path, code):
        from mcp_servers.verifier_gate import Check
        return [Check(tool="demo", ran=True, ok=True, output="pass")]

    def pub(artifact_id):
        raise OSError("full")

    def setup(host):
        host.verifier("demolang", ".demo", check_fn, publish=pub)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("demolang", _make_plugin("demolang", setup))])
    assert all(r["ok"] for r in registry.report)
    plugin_api.set_active(registry)
    try:
        result = vg.verify_artifact("x", "demolang", db_path=tmp_path / "k.db")
        assert result["verified"] is True  # checks passed
        arts = result["artifacts"]
        assert "error" in arts
        assert "full" in arts["error"]
    finally:
        plugin_api.set_active(None)


def test_publish_is_not_asked_when_the_checks_fail(tmp_path, monkeypatch):
    exports_dir = tmp_path / "exports"
    exports_dir.mkdir()
    monkeypatch.setenv("FARADAY_EXPORTS", str(exports_dir))

    called = []

    def check_fn(path, code):
        from mcp_servers.verifier_gate import Check
        return [Check(tool="demo", ran=True, ok=False, output="fail")]

    def pub(artifact_id):
        called.append(artifact_id)
        return {"model": "/x/a.demo"}

    def setup(host):
        host.verifier("demolang", ".demo", check_fn, publish=pub)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("demolang", _make_plugin("demolang", setup))])
    assert all(r["ok"] for r in registry.report)
    plugin_api.set_active(registry)
    try:
        result = vg.verify_artifact("x", "demolang", db_path=tmp_path / "k.db")
        assert result["verified"] is False
        assert len(called) == 0
    finally:
        plugin_api.set_active(None)


def test_a_core_language_never_uses_a_plugin_publish_hook(tmp_path, monkeypatch):
    exports_dir = tmp_path / "exports"
    exports_dir.mkdir()
    monkeypatch.setenv("FARADAY_EXPORTS", str(exports_dir))

    def check_fn(path, code):
        from mcp_servers.verifier_gate import Check
        return [Check(tool="demo", ran=True, ok=True, output="pass")]

    def pub(artifact_id):
        return {"model": "/x/a.demo"}

    def setup(host):
        host.verifier("python", ".py", check_fn, publish=pub)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("demolang", _make_plugin("demolang", setup))])
    assert all(r["ok"] for r in registry.report)
    plugin_api.set_active(registry)
    try:
        result = vg.verify_artifact("print('hi')", "python", db_path=tmp_path / "k.db")
        assert result["verified"] is True
        arts = result["artifacts"]
        assert "code" in arts
        assert "model" not in arts
    finally:
        plugin_api.set_active(None)


# ---------------------------------------------------------------------------
# Rule category tests
# ---------------------------------------------------------------------------

def test_a_plugin_can_add_a_rule_category(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DB", str(tmp_path / "k.db"))

    def setup(host):
        host.rule_category("demo_rules")

    registry = plugin_api.load_plugins({}, entry_points=[_ep("demolang", _make_plugin("demolang", setup))])
    assert all(r["ok"] for r in registry.report)
    plugin_api.set_active(registry)
    try:
        cats = knowledge.rule_categories()
        assert cats[-1] == "demo_rules"
        assert cats[: len(knowledge.RULE_CATEGORIES)] == knowledge.RULE_CATEGORIES
        with knowledge.Knowledge(tmp_path / "k.db") as kb:
            rule_id = kb.add_rule("demo_rules", "always use pathlib for paths")
            assert rule_id > 0
    finally:
        plugin_api.set_active(None)

    plugin_api.set_active(None)
    with pytest.raises(knowledge.KnowledgeError, match="unknown rule category"):
        with knowledge.Knowledge(tmp_path / "k2.db") as kb:
            kb.add_rule("demo_rules", "always use pathlib for paths")


def test_the_reflection_prompt_and_filter_use_plugin_categories(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DB", str(tmp_path / "k.db"))

    def setup(host):
        host.rule_category("demo_rules")

    registry = plugin_api.load_plugins({}, entry_points=[_ep("demolang", _make_plugin("demolang", setup))])
    assert all(r["ok"] for r in registry.report)
    plugin_api.set_active(registry)
    try:
        prompt = reflect.build_prompt([{"language": "python", "attempt": 1, "model": "m", "error_snippet": "err"}])
        assert "demo_rules" in prompt
        accepted, rejected = reflect.parse_rules(
            '[{"category": "demo_rules", "rule": "' + "a" * 40 + '"}]'
        )
        assert len(accepted) == 1
        assert accepted[0]["category"] == "demo_rules"
    finally:
        plugin_api.set_active(None)

    plugin_api.set_active(None)
    accepted, rejected = reflect.parse_rules(
        '[{"category": "demo_rules", "rule": "' + "a" * 40 + '"}]'
    )
    assert len(accepted) == 0
    assert any("unknown category" in r for r in rejected)


def test_rule_category_names_are_checked():
    # load_plugins isolates a failing setup into registry.report; the refusal
    # itself is a PluginError raised by host.rule_category.
    def setup(host):
        host.rule_category("Demo Rules")

    registry = plugin_api.load_plugins({}, entry_points=[_ep("bad", _make_plugin("bad", setup))])
    assert registry.report[0]["ok"] is False
    assert "Demo Rules" in registry.report[0]["error"]
    assert "demo_rules" not in registry.rule_categories

    def setup2(host):
        host.rule_category("")

    registry = plugin_api.load_plugins({}, entry_points=[_ep("bad", _make_plugin("bad", setup2))])
    assert registry.report[0]["ok"] is False
    assert "does not match" in registry.report[0]["error"]

    def setup3(host):
        host.rule_category("python_style")

    registry = plugin_api.load_plugins({}, entry_points=[_ep("bad", _make_plugin("bad", setup3))])
    assert registry.report[0]["ok"] is False
    assert "python_style" in registry.report[0]["error"]


def test_the_memory_server_reports_plugin_categories(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DB", str(tmp_path / "k.db"))

    def setup(host):
        host.rule_category("demo_rules")

    registry = plugin_api.load_plugins({}, entry_points=[_ep("demolang", _make_plugin("demolang", setup))])
    assert all(r["ok"] for r in registry.report)
    plugin_api.set_active(registry)
    try:
        from mcp_servers import sqlite_memory
        result = sqlite_memory.memory_stats()
        assert result["ok"] is True
        assert "demo_rules" in result["stats"]["categories"]
    finally:
        plugin_api.set_active(None)


# ---------------------------------------------------------------------------
# Benchmark tasks from plugin folders
# ---------------------------------------------------------------------------

def test_benchmark_tasks_come_from_plugin_folders(tmp_path, monkeypatch):
    plugin_dir = tmp_path / "plugin_data"
    plugin_dir.mkdir()
    tasks_file = plugin_dir / "benchmark_tasks.yaml"
    tasks_file.write_text(yaml.dump({"tasks": [{"id": "demo-one", "title": "t", "prompt": "p", "must_include": ["x"]}]}))

    def setup(host):
        host.data_dir(plugin_dir)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("demolang", _make_plugin("demolang", setup))])
    assert all(r["ok"] for r in registry.report)
    plugin_api.set_active(registry)
    try:
        result = benchmark.load_tasks()
        ids = [t["id"] for t in result["tasks"]]
        assert "demo-one" in ids
        assert ids[-1] == "demo-one"
        plugin_api.set_active(plugin_api.Registry())
        no_plugin = benchmark.load_tasks()
        assert result["digest"] != no_plugin["digest"]
    finally:
        plugin_api.set_active(None)

    plugin_api.set_active(plugin_api.Registry())
    try:
        no_plugin = benchmark.load_tasks()
        core_bytes = Path("config/benchmark_tasks.yaml").read_bytes()
        expected_digest = hashlib.sha256(core_bytes).hexdigest()[:16]
        assert no_plugin["digest"] == expected_digest
    finally:
        plugin_api.set_active(None)


def test_an_explicit_tasks_file_is_loaded_exactly_as_written(tmp_path, monkeypatch):
    plugin_dir = tmp_path / "plugin_data"
    plugin_dir.mkdir()
    tasks_file = plugin_dir / "benchmark_tasks.yaml"
    tasks_file.write_text(yaml.dump({"tasks": [{"id": "demo-one", "title": "t", "prompt": "p", "must_include": ["x"]}]}))

    def setup(host):
        host.data_dir(plugin_dir)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("demolang", _make_plugin("demolang", setup))])
    assert all(r["ok"] for r in registry.report)
    plugin_api.set_active(registry)
    try:
        explicit = tmp_path / "explicit.yaml"
        explicit.write_text(yaml.dump({"tasks": [{"id": "explicit-one", "title": "t", "prompt": "p", "must_include": ["x"]}]}))
        result = benchmark.load_tasks(explicit)
        ids = [t["id"] for t in result["tasks"]]
        assert ids == ["explicit-one"]
    finally:
        plugin_api.set_active(None)


def test_a_plugin_task_id_that_core_already_has_is_refused(tmp_path, monkeypatch):
    plugin_dir = tmp_path / "plugin_data"
    plugin_dir.mkdir()
    core_result = benchmark.load_tasks()
    core_ids = [t["id"] for t in core_result["tasks"]]
    clash_id = core_ids[0]
    tasks_file = plugin_dir / "benchmark_tasks.yaml"
    tasks_file.write_text(yaml.dump({"tasks": [{"id": clash_id, "title": "t", "prompt": "p", "must_include": ["x"]}]}))

    def setup(host):
        host.data_dir(plugin_dir)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("demolang", _make_plugin("demolang", setup))])
    assert all(r["ok"] for r in registry.report)
    plugin_api.set_active(registry)
    try:
        with pytest.raises(ValueError, match=clash_id):
            benchmark.load_tasks()
    finally:
        plugin_api.set_active(None)

    tasks_file.write_text(yaml.dump({"tasks": [{"id": "no-prompt", "title": "t", "must_include": ["x"]}]}))
    registry2 = plugin_api.load_plugins({}, entry_points=[_ep("demolang", _make_plugin("demolang", setup))])
    plugin_api.set_active(registry2)
    try:
        with pytest.raises(ValueError):
            benchmark.load_tasks()
    finally:
        plugin_api.set_active(None)


def test_two_plugins_add_tasks_in_plugin_name_order(tmp_path, monkeypatch):
    dir_a = tmp_path / "a_data"
    dir_a.mkdir()
    (dir_a / "benchmark_tasks.yaml").write_text(yaml.dump({"tasks": [{"id": "a-task", "title": "t", "prompt": "p", "must_include": ["x"]}]}))

    dir_b = tmp_path / "b_data"
    dir_b.mkdir()
    (dir_b / "benchmark_tasks.yaml").write_text(yaml.dump({"tasks": [{"id": "b-task", "title": "t", "prompt": "p", "must_include": ["x"]}]}))

    def setup_a(host):
        host.data_dir(dir_a)

    def setup_b(host):
        host.data_dir(dir_b)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("b", _make_plugin("b", setup_b)), _ep("a", _make_plugin("a", setup_a))])
    plugin_api.set_active(registry)
    try:
        result = benchmark.load_tasks()
        ids = [t["id"] for t in result["tasks"]]
        assert ids[-2] == "a-task"
        assert ids[-1] == "b-task"
    finally:
        plugin_api.set_active(None)
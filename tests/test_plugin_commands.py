"""Tests for plugin_commands: dispatch, clash reporting, REPL integration."""
from __future__ import annotations

import io
from contextlib import redirect_stderr
from types import SimpleNamespace

import pytest

from faraday_ops import cli, plugin_api, plugin_commands, repl


def _ep(name, plugin=None, error=None):
    def load():
        if error:
            raise error
        return plugin

    return SimpleNamespace(name=name, load=load)


def test_a_plugin_command_runs_as_a_top_level_command(monkeypatch):
    seen = []

    def handler(argv):
        seen.append(argv)
        return 3

    def setup(host):
        host.cli("demo-run", "test command", handler)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)
    code = cli.main(["demo-run", "a", "--b"])
    assert code == 3
    assert seen == [["a", "--b"]]


def test_global_flags_before_the_name_reach_the_plugin(monkeypatch):
    seen = []

    def handler(argv):
        seen.append(argv)
        return 0

    def setup(host):
        host.cli("demo-run", "test", handler)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)
    code = cli.main(["--color", "never", "-q", "demo-run", "x"])
    assert code == 0
    assert seen == [["--color", "never", "-q", "x"]]


def test_config_before_the_name_reaches_the_plugin(monkeypatch):
    seen = []

    def handler(argv):
        seen.append(argv)
        return 0

    def setup(host):
        host.cli("demo-run", "test", handler)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)
    code = cli.main(["--config", "c.yaml", "demo-run", "x"])
    assert code == 0
    assert seen == [["--config", "c.yaml", "x"]]


def test_a_handler_that_returns_none_is_success(monkeypatch):
    def handler(argv):
        return None

    def setup(host):
        host.cli("demo-run", "test", handler)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)
    code = cli.main(["demo-run"])
    assert code == 0


def test_a_failing_plugin_command_is_one_line_not_a_trace(monkeypatch):
    def handler(argv):
        raise ValueError("bad")

    def setup(host):
        host.cli("demo-fail", "test", handler)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)
    err = io.StringIO()
    with redirect_stderr(err):
        code = cli.main(["demo-fail"])
    assert code == 1
    text = err.getvalue()
    assert "plugin command 'demo-fail'" in text
    assert "bad" in text
    assert "Traceback" not in text


def test_a_plugin_command_beats_the_directory_shortcut(monkeypatch, tmp_path):
    seen = []

    def handler(argv):
        seen.append(argv)
        return 0

    def setup(host):
        host.cli("demo-run", "test", handler)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "demo-run").mkdir()
    code = cli.main(["demo-run"])
    assert code == 0
    assert seen == [[]]


def test_core_wins_a_name_clash_and_the_clash_is_reported(monkeypatch, capsys):
    def handler(argv):
        return 9

    def setup(host):
        host.cli("version", "clash", handler)

    ep = _ep("acme", plugin_api.Plugin("acme", setup))
    registry = plugin_api.load_plugins({}, entry_points=[ep])
    plugin_api.set_active(registry)
    code = cli.main(["version"])
    assert code == 0
    messages = plugin_commands.report_clashes(registry, cli._COMMANDS)
    assert len(messages) == 1
    assert "version" in messages[0]
    assert len(registry.report) == 2
    assert registry.report[1]["name"] == "acme"
    assert registry.report[1]["ok"] is False
    plugin_commands.report_clashes(registry, cli._COMMANDS)
    assert len(registry.report) == 2
    monkeypatch.setattr(plugin_api, "discover", lambda: [ep])
    capsys.readouterr()
    assert cli.main(["plugins"]) == 0
    import json
    payload = json.loads(capsys.readouterr().out)
    assert any(row["name"] == "acme" for row in payload["failed"])


def test_an_unknown_command_still_goes_to_argparse(monkeypatch):
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["no-such-command"])
    assert exc_info.value.code == 2


def test_commands_are_looked_up_when_called_not_when_imported():
    assert plugin_commands.lookup("demo-run") is None

    def handler(argv):
        return 0

    def setup(host):
        host.cli("demo-run", "test", handler)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)
    assert plugin_commands.lookup("demo-run") is not None
    plugin_api.set_active(plugin_api.Registry())
    assert plugin_commands.lookup("demo-run") is None


def test_the_repl_returns_a_plugin_commands_output():
    def handler(argv):
        print("hello")
        return 0

    def setup(host):
        host.cli("demo-run", "test", handler)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)
    state = repl.ReplState(cfg={})
    result = repl.handle(state, "/demo-run x")
    assert result["ok"] is True
    assert result["output"] == "hello\n"
    assert result["exit"] is False


def test_the_repl_turns_an_int_and_a_dict_into_the_repl_shape():
    def handler_int(argv):
        return 4

    def handler_dict(argv):
        return {"ok": True, "output": "x"}

    def handler_raise(argv):
        raise ValueError("bad")

    def setup(host):
        host.cli("demo-int", "test", handler_int)
        host.cli("demo-dict", "test", handler_dict)
        host.cli("demo-raise", "test", handler_raise)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)
    state = repl.ReplState(cfg={})
    result = repl.handle(state, "/demo-int")
    assert result["ok"] is False
    assert result["exit"] is False
    result = repl.handle(state, "/demo-dict")
    assert result["ok"] is True
    assert result["output"] == "x"
    assert result["exit"] is False
    result = repl.handle(state, "/demo-raise")
    assert result["ok"] is False
    assert "ValueError" in result["output"]


def test_repl_help_lists_plugin_commands():
    def handler(argv):
        return 0

    def setup(host):
        host.cli("demo-run", "test command", handler)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)
    state = repl.ReplState(cfg={})
    result = repl.handle(state, "/help")
    assert "plugin commands" in result["output"]
    assert "/demo-run" in result["output"]
    plugin_api.set_active(plugin_api.Registry())
    result = repl.handle(state, "/help")
    assert "plugin commands" not in result["output"]


def test_without_a_plugin_mission_and_drive_are_unknown_commands():
    plugin_api.set_active(plugin_api.Registry())
    state = repl.ReplState(cfg={})
    result = repl.handle(state, "/mission")
    assert result["ok"] is False
    assert "unknown command" in result["output"]
    result = repl.handle(state, "/drive x", approve=lambda *_a: True)
    assert result["ok"] is False
    assert "unknown command" in result["output"]


def test_cli_and_repl_do_not_import_the_autopilot_modules():
    import re

    cli_text = open("faraday_ops/cli.py").read()
    repl_text = open("faraday_ops/repl.py").read()
    assert not re.search(r"from \. import (self_build|conductor|drive)\b", cli_text)
    assert not re.search(r"from \. import (self_build|conductor|drive)\b", repl_text)
    assert not hasattr(cli, "unshipped_commands")


def test_repl_plugin_command_sees_current_repl_cfg():
    seen = []

    def handler(argv):
        del argv
        seen.append(plugin_commands.current_repl_cfg())
        return {"ok": True, "output": "ok"}

    def setup(host):
        host.cli("cfg-probe", "read repl cfg", handler)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)
    cfg = {"self_build": {"mission": {"provider": "copilot"}}}
    state = repl.ReplState(cfg=cfg)
    result = repl.handle(state, "/cfg-probe")
    assert result["ok"] is True
    assert seen == [cfg]
    assert plugin_commands.current_repl_cfg() is None


def test_plugin_cli_policy_gates_plan_mode_and_smart_write():
    calls = []

    def handler(argv):
        calls.append(argv)
        return {"ok": True, "output": "built"}

    def policy(args):
        return ("write", " ".join(args).strip()) if args else None

    def setup(host):
        host.cli("demo-write", "write artifact", handler, policy=policy)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)

    # Without args, policy returns None (read-only)
    assert repl.command_policy(repl.ReplState(cfg={}), "/demo-write", []) is None
    assert repl.command_policy(repl.ReplState(cfg={}), "/demo-write", ["x.txt"]) == ("write", "x.txt")

    # Plan mode refuses before handler runs
    plan_state = repl.ReplState(cfg={}, session=repl.session_mod.Session(mode="plan", perms="yolo"))
    blocked = repl.handle(plan_state, "/demo-write x.txt")
    assert blocked["ok"] is False
    assert blocked["policy"]["rule"] == "mode.plan"
    assert calls == []

    # Smart mode auto-approves write without prompting
    smart_state = repl.ReplState(cfg={}, session=repl.session_mod.Session(perms="smart"))
    allowed = repl.handle(
        smart_state,
        "/demo-write x.txt",
        approve=lambda *_a: (_ for _ in ()).throw(AssertionError("prompted")),
    )
    assert allowed["ok"] is True
    assert allowed["policy"]["rule"] == "perms.smart.write"
    assert calls == [["x.txt"]]


def test_cli_plugin_command_handles_dict_result(capsys):
    def handler_ok(argv):
        return {"ok": True, "output": f"mission ok: {' '.join(argv)}"}

    def handler_fail(argv):
        del argv
        return {"ok": False, "output": "mission failed\n"}

    def setup(host):
        host.cli("demo-dict-ok", "ok dict", handler_ok)
        host.cli("demo-dict-fail", "fail dict", handler_fail)

    registry = plugin_api.load_plugins({}, entry_points=[_ep("acme", plugin_api.Plugin("acme", setup))])
    plugin_api.set_active(registry)

    code_ok = cli.main(["demo-dict-ok", "status"])
    out_ok = capsys.readouterr()
    assert code_ok == 0
    assert out_ok.out == "mission ok: status\n"
    assert out_ok.err == ""

    code_fail = cli.main(["demo-dict-fail"])
    out_fail = capsys.readouterr()
    assert code_fail == 1
    assert out_fail.out == "mission failed\n"
    assert out_fail.err == ""

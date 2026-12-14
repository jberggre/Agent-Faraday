"""Hermetic tests for opt-in third-party plugin subprocess sandboxing."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from faraday_ops import plugin_api, plugin_sandbox
from faraday_ops.plugin_api import Plugin, PluginError


def _write_temp_plugin(tmp_path: Path, module_name: str, body: str) -> str:
    target = tmp_path / f"{module_name}.py"
    target.write_text(body, encoding="utf-8")
    return f"{module_name}:PLUGIN"


def test_isolated_plugin_runs_tool_check_command_and_goal_source_out_of_process(tmp_path: Path) -> None:
    spec = _write_temp_plugin(
        tmp_path,
        "ext_demo_mod",
        """
import os
from faraday_ops.plugin_api import Plugin

def _setup(host):
    host.tool("demo-echo", "echo args", {"type": "object"}, lambda ctx, args: {"pid": os.getpid(), "args": args})
    host.health("demo-up", lambda: {"ok": True, "pid": os.getpid()})
    host.cli("demo-cli", "demo cmd", lambda argv: 7 if argv == ["go"] else 2)
    host.goal_source("demo-goal", lambda *args, **kwargs: {"score": 42, "args": list(args), "kwargs": kwargs, "pid": os.getpid()})
    host.config_section("demo-cfg", {"type": "object"}, {"enabled": True})

PLUGIN = Plugin("ext-demo", _setup)
""",
    )
    ep = SimpleNamespace(
        name="ext-demo",
        value=spec,
        load=lambda: (_ for _ in ()).throw(AssertionError("must not load in-process")),
    )
    cfg = {
        "plugins": {
            "isolate_third_party": True,
            "sandbox_sys_path": [str(tmp_path)],
        }
    }
    registry = plugin_api.load_plugins(cfg, entry_points=[ep])
    assert "ext_demo_mod" not in sys.modules
    assert registry.report == [{"name": "ext-demo", "ok": True, "error": "", "isolated": True}]

    host_pid = os.getpid()
    tool_res = registry.tools["demo-echo"].handler(None, {"x": 1})
    assert tool_res["args"] == {"x": 1}
    assert tool_res["pid"] != host_pid

    check_res = registry.checks["demo-up"].fn()
    assert check_res["ok"] is True
    assert check_res["pid"] != host_pid

    assert registry.commands["demo-cli"].handler(["go"]) == 7
    assert registry.commands["demo-cli"].handler(["other"]) == 2

    goal_res = registry.goal_sources["demo-goal"].measure("a", limit=3)
    assert goal_res["score"] == 42
    assert goal_res["args"] == ["a"]
    assert goal_res["kwargs"] == {"limit": 3}
    assert goal_res["pid"] != host_pid
    assert "demo-cfg" in registry.config_sections


def test_isolated_plugin_env_scrubs_parent_and_other_plugin_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-parent-secret")
    monkeypatch.setenv("FARADAY_PLUGIN_OTHER__SECRET", "other-secret")
    monkeypatch.setenv("FARADAY_PLUGIN_EXT_ENV__TOKEN", "scoped-token-123")

    spec = _write_temp_plugin(
        tmp_path,
        "ext_env_mod",
        """
import os
from faraday_ops.plugin_api import Plugin

def _setup(host):
    secret_val = host.secret("token")
    host.tool(
        "inspect-env",
        "inspect env",
        {"type": "object"},
        lambda ctx, args: {
            "secret": secret_val,
            "env_keys": sorted(os.environ.keys()),
            "has_openai": "OPENAI_API_KEY" in os.environ,
            "has_other": "FARADAY_PLUGIN_OTHER__SECRET" in os.environ,
            "token_val": os.environ.get("FARADAY_PLUGIN_EXT_ENV__TOKEN"),
        },
    )

PLUGIN = Plugin("ext-env", _setup)
""",
    )
    ep = SimpleNamespace(
        name="ext-env",
        value=spec,
        load=lambda: (_ for _ in ()).throw(AssertionError("must not load in-process")),
    )
    registry = plugin_api.load_plugins(
        {"plugins": {"isolate_third_party": True, "sandbox_sys_path": [str(tmp_path)]}},
        entry_points=[ep],
    )
    out = registry.tools["inspect-env"].handler(None, {})
    assert out["secret"] == "scoped-token-123"
    assert out["token_val"] == "scoped-token-123"
    assert out["has_openai"] is False
    assert out["has_other"] is False
    assert "FARADAY_PLUGIN_EXT_ENV__TOKEN" in out["env_keys"]


def test_isolated_plugin_crash_and_timeout_contained(tmp_path: Path) -> None:
    spec = _write_temp_plugin(
        tmp_path,
        "ext_fault_mod",
        """
import os
import time
from faraday_ops.plugin_api import Plugin

def _crash(ctx, args):
    os._exit(2)

def _hang(ctx, args):
    time.sleep(5.0)
    return {"ok": True}

def _setup(host):
    host.tool("fault-crash", "crash worker", {}, _crash)
    host.tool("fault-hang", "hang worker", {}, _hang)

PLUGIN = Plugin("ext-fault", _setup)
""",
    )
    ep = SimpleNamespace(name="ext-fault", value=spec, load=lambda: None)
    registry = plugin_api.load_plugins(
        {
            "plugins": {
                "isolate_third_party": True,
                "sandbox_timeout_s": 0.3,
                "sandbox_sys_path": [str(tmp_path)],
            }
        },
        entry_points=[ep],
    )
    with pytest.raises(PluginError):
        registry.tools["fault-crash"].handler(None, {})
    with pytest.raises(PluginError, match="timed out"):
        registry.tools["fault-hang"].handler(None, {})


def test_trusted_plugin_loads_in_process_and_missing_spec_fails_closed() -> None:
    called: list[str] = []

    def _trusted_setup(host):
        called.append("trusted")
        host.tool("trusted-t", "trusted", {}, lambda c, a: {"ok": True})

    eps = [
        SimpleNamespace(name="my-trusted", value="external_pkg:PLUGIN", load=lambda: Plugin("my-trusted", _trusted_setup)),
        SimpleNamespace(name="untrusted-no-spec", load=lambda: (_ for _ in ()).throw(AssertionError("never called"))),
    ]
    registry = plugin_api.load_plugins(
        {"plugins": {"isolate_third_party": True, "trusted": ["my-trusted"]}},
        entry_points=eps,
    )
    assert called == ["trusted"]
    assert registry.report[0] == {"name": "my-trusted", "ok": True, "error": ""}
    assert registry.report[1]["name"] == "untrusted-no-spec"
    assert registry.report[1]["ok"] is False
    assert registry.report[1]["isolated"] is True
    assert "module:attr" in registry.report[1]["error"]


def test_build_worker_command_bwrap_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/bwrap" if name == "bwrap" else None)
    cmd = plugin_sandbox.build_worker_command(
        "demo_mod:PLUGIN",
        "demo",
        "manifest",
        python_exe="/usr/bin/python3",
        use_bwrap=True,
    )
    assert cmd[0] == "/usr/bin/bwrap"
    for expected in ("--ro-bind", "--unshare-net", "--die-with-parent", "--"):
        assert expected in cmd
    assert cmd[-1] == "demo_mod:PLUGIN"

    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(PluginError, match="bwrap requested but not installed"):
        plugin_sandbox.build_worker_command("demo_mod:PLUGIN", "demo", "manifest", use_bwrap=True)

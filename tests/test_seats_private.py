"""Private turns are a hard invariant: no hosted models and no side doors."""
from __future__ import annotations

import time

import pytest

from faraday_ops import budget, seats, session
from faraday_ops.workbench import delegate, tools
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import FakeModel, ModelReply, _is_hosted
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.tools import ToolContext, ToolError, ToolRegistry


def _cfg(tmp_path, *, hosted_fallback=False):
    local = {"provider": "ollama", "model": "gemma4:12b", "private_ok": True,
             "tools_measured": True, "context_tokens": 8192, "think": False}
    cloud = {"provider": "openai", "base_url": "https://api.example.com/v1",
             "model": "cloud-1", "api_key_env": "FARADAY_TEST_KEY",
             "private_ok": False, "tools_measured": True, "context_tokens": 16384}
    chat = ["chat:local", "chat:cloud"] if hosted_fallback else ["chat:local"]
    return {
        "data_dir": str(tmp_path / "data"),
        "workbench": {"runtime": {"provider": "ollama", "model": "old", "allow_hosted": True}},
        "spend": {"monthly_cap_usd": 10, "prices": {"cloud-1": {"input": 1, "output": 1}}},
        "offload": {"providers": [
            {"name": "copilot", "mode": "batch", "command": ["x", "{prompt}"]},
        ]},
        "seats": {
            "private_keywords": ["top secret"],
            "chat_providers": {"local": local, "cloud": cloud},
            "seats": {
                "desk": {"chat": chat, "delegate": ["cli:copilot"]},
                "cloud-desk": {"chat": ["chat:cloud"], "delegate": ["cli:copilot"]},
            },
            "presets": {"auto": ["cloud-desk"], "deep": ["desk"], "fast": ["cloud-desk"],
                        "private": ["desk"]},
        },
    }


def _runtime(tmp_path, cfg, model, *, factory=None):
    store = WorkbenchStore(tmp_path / "wb.db")
    return AgentRuntime(
        cfg, store=store, bus=EventBus(store),
        model_factory=factory or (lambda _cfg, _agent: model),
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )


def _wait(runtime, run_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = runtime.store.run(run_id) or {}
        if row.get("status") in ("succeeded", "failed", "cancelled"):
            return row
        time.sleep(0.01)
    pytest.fail("run did not finish")


def _started(runtime, run_id):
    return next(item["data"] for item in runtime.events(run_id)["events"]
                if item["kind"] == "run.started")


def test_private_selection_uses_a_loopback_chat_model_and_no_hosted_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "test-key")
    seen = {}

    def factory(cfg, _agent):
        seen["section"] = dict(cfg["workbench"]["runtime"])
        return FakeModel([ModelReply(text="done")])

    cfg = _cfg(tmp_path, hosted_fallback=True)
    runtime = _runtime(tmp_path, cfg, None, factory=factory)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    started = runtime.start(RunRequest("keep this local", str(workspace), route="private"))
    _wait(runtime, started["run_id"])
    section = seen["section"]
    assert section["provider"] == "ollama"
    assert section["allow_hosted"] is False
    assert all(not _is_hosted(spec, section) for spec in section["fallbacks"])
    assert _started(runtime, started["run_id"])["private"] is True


def test_provider_entry_can_mark_its_private_model_as_seeing_images(tmp_path):
    cfg = _cfg(tmp_path)
    cfg["seats"]["chat_providers"]["local"]["sees_images"] = True
    result = seats.resolve(cfg, route="private", prompt="operate the window")

    assert result.private
    assert result.seat == "desk"
    assert result.vision_input is True
    assert result.chat_spec["model"] == "gemma4:12b"


def test_another_provider_does_not_inherit_sees_images(tmp_path):
    cfg = _cfg(tmp_path)
    cfg["seats"]["chat_providers"]["cloud"]["sees_images"] = True
    result = seats.resolve(cfg, route="private", prompt="operate the window")
    assert result.vision_input is False


def test_a_private_prompt_keyword_marks_the_run_private(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "test-key")
    runtime = _runtime(tmp_path, _cfg(tmp_path), FakeModel([ModelReply(text="done")]))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    started = runtime.start(RunRequest("this is TOP SECRET", str(workspace)))
    _wait(runtime, started["run_id"])
    payload = _started(runtime, started["run_id"])
    assert payload["route"] == "auto" and payload["private"] is True
    assert payload["provider"] == "ollama"


def test_a_hosted_only_private_seat_falls_back_to_the_local_default_never_to_the_cloud(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "test-key")
    cfg = _cfg(tmp_path)
    cfg["seats"]["presets"]["private"] = ["cloud-desk"]
    seen = {}

    def factory(model_cfg, _agent):
        seen["spec"] = model_cfg["workbench"]["runtime"]
        return FakeModel([ModelReply(text="done")])

    runtime = _runtime(tmp_path, cfg, None, factory=factory)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    started = runtime.start(RunRequest("secret", str(workspace), route="private"))
    _wait(runtime, started["run_id"])
    assert not _is_hosted(seen["spec"], seen["spec"])
    assert seen["spec"]["allow_hosted"] is False
    assert _started(runtime, started["run_id"])["private"] is True


def test_a_private_run_refuses_when_the_only_model_is_hosted(tmp_path):
    cfg = _cfg(tmp_path)
    cfg["workbench"]["runtime"] = {
        "provider": "openai", "base_url": "https://api.example.com/v1", "model": "cloud-1",
        "api_key_env": "FARADAY_TEST_KEY", "allow_hosted": True,
    }
    del cfg["seats"]
    runtime = _runtime(tmp_path, cfg, FakeModel([ModelReply(text="done")]))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    with pytest.raises(Exception, match="loopback"):
        runtime.start(RunRequest("secret", str(workspace), route="private"))


def test_private_tool_definitions_drop_every_network_and_delegate_tool():
    names = {d["function"]["name"] for d in ToolRegistry().tool_definitions({}, private=True)}
    assert {"delegate", "web_fetch", "web_search", "mcp_call", "memory_note"}.isdisjoint(names)
    assert {"shell_run", "proc_start", "fs_read"}.issubset(names)


def test_a_stale_network_tool_call_is_refused_at_call_time(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(tools, "_run_argv", lambda *a, **k: calls.append("shell") or None)
    monkeypatch.setattr(delegate.offload_mod, "run", lambda *a, **k: calls.append("delegate") or {})
    ctx = ToolContext(tmp_path, session.Session(perms="manual"), cfg={}, private=True)
    registry = ToolRegistry()
    for name, args in (
        ("shell_run", {"script": "echo hi", "network": True}),
        ("proc_start", {"argv": ["curl", "example.com"], "network": True}),
        ("web_fetch", {"url": "https://example.com"}),
        ("delegate", {"prompt": "send this"}),
    ):
        result = registry.call(name, args, ctx)
        assert result.ok is False
        assert "private" in result.error
    assert calls == []


def test_delegate_and_the_tool_handler_refuse_privately_on_their_own(tmp_path, monkeypatch):
    monkeypatch.setattr(delegate.offload_mod, "run", lambda *a, **k: pytest.fail("delegated"))
    cfg = _cfg(tmp_path)
    with pytest.raises(ToolError, match="private"):
        delegate.choose(cfg, [], None, private=True)
    with pytest.raises(ToolError, match="private"):
        tools._delegate(
            ToolContext(tmp_path, session.Session(perms="manual"), cfg=cfg, private=True),
            {"prompt": "still send it"},
        )


def test_a_private_turn_locks_every_later_turn_in_the_session(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "test-key")
    runtime = _runtime(tmp_path, _cfg(tmp_path), FakeModel([ModelReply(text="done")]))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    first = runtime.start(RunRequest("private first", str(workspace), route="private"))
    _wait(runtime, first["run_id"])
    assert _started(runtime, first["run_id"])["provider"] == "ollama"
    second = runtime.start(
        RunRequest("now please use the cloud", str(workspace), session_id=first["session_id"], route="fast")
    )
    _wait(runtime, second["run_id"])
    payload = _started(runtime, second["run_id"])
    assert payload["private"] is True
    assert payload["provider"] == "ollama"
    assert payload["model"] == "gemma4:12b"


def test_private_tools_and_compaction_window_are_inherited_by_the_loop_and_subagents(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "test-key")
    model = FakeModel([
        ModelReply(tool_calls=[{"name": "agent_spawn", "arguments": {"prompt": "summarise"}}]),
        ModelReply(text="sub answer"),
        ModelReply(text="done"),
    ])
    runtime = _runtime(tmp_path, _cfg(tmp_path), model)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    started = runtime.start(RunRequest("private work", str(workspace), route="private"))
    _wait(runtime, started["run_id"])
    parent_names = {call["function"]["name"] for call in model.calls[0]["tools"]}
    sub_names = {call["function"]["name"] for call in model.calls[1]["tools"]}
    assert {"delegate", "web_fetch", "mcp_call"}.isdisjoint(parent_names | sub_names)
    context = next(item["data"] for item in runtime.events(started["run_id"])["events"]
                   if item["kind"] == "run.context")
    assert context["window_tokens"] == int(8192 * 0.6)

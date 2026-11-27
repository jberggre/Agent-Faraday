"""The workbench loop: budgets sized for real coding work, every tool call run."""

from __future__ import annotations

from pathlib import Path

from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from test_workbench_runtime import make_runtime, wait_for


def test_default_budgets_fit_a_real_coding_task(tmp_path: Path) -> None:
    runtime, *_ = make_runtime(tmp_path, [])
    assert runtime.max_steps == 60
    assert runtime.runtime_s == 1800.0


def test_a_mode_can_carry_its_own_step_budget(tmp_path: Path) -> None:
    replies = [
        ModelReply(tool_calls=[{"name": "fs_list", "arguments": {"path": "."}}])
        for _ in range(5)
    ]
    runtime, *_rest, workspace, _store, _bus = make_runtime(
        tmp_path,
        replies,
        cfg={"workbench": {"runtime": {"modes": {"plan": {"max_steps": 2}}}}},
    )
    assert isinstance(runtime, AgentRuntime)
    started = runtime.start(RunRequest("look around", str(workspace), mode="plan"))
    payload = wait_for(runtime, started["run_id"], {"failed"})
    terminal = next(e for e in payload["events"] if e["kind"] == "run.failed")
    assert "step budget spent (2)" in terminal["data"]["reason"]


def test_every_tool_call_in_one_reply_is_run_in_order(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    {"name": "fs_read", "arguments": {"path": "a.txt"}},
                    {"name": "fs_read", "arguments": {"path": "b.txt"}},
                ]
            ),
            ModelReply(text="both read"),
        ],
    )
    (workspace / "a.txt").write_text("alpha\n", encoding="utf-8")
    (workspace / "b.txt").write_text("beta\n", encoding="utf-8")
    started = runtime.start(RunRequest("read both", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    second = fake.calls[1]["messages"]
    tools = [m for m in second if m["role"] == "tool"]
    assert [t["content"].strip() for t in tools][-2:] == ["alpha", "beta"]
    assistant = [m for m in second if m["role"] == "assistant" and m.get("tool_calls")]
    assert len(assistant[-1]["tool_calls"]) == 2
    ids = {c["id"] for c in assistant[-1]["tool_calls"]}
    assert ids == {t["tool_call_id"] for t in tools[-2:]}


def test_an_unanswered_approval_ends_at_the_modes_runtime(tmp_path: Path) -> None:
    runtime, *_rest, workspace, _store, _bus = make_runtime(
        tmp_path,
        [ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "x.txt", "content": "x"}}])],
        cfg={"workbench": {"runtime": {"modes": {"build": {"runtime_s": 0.4}}}}},
        approval_timeout_s=30,
    )
    started = runtime.start(RunRequest("write", str(workspace), mode="build"))
    payload = wait_for(runtime, started["run_id"], {"failed"}, timeout=5.0)
    terminal = next(e for e in payload["events"] if e["kind"] == "run.failed")
    assert "runtime budget spent (0.4s)" in terminal["data"]["reason"]


def test_a_tool_call_written_as_text_is_run(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(text='Reading.\n<tool_call>{"name": "fs_read", "arguments": {"path": "n.txt"}}</tool_call>'),
            ModelReply(text="read it"),
        ],
    )
    (workspace / "n.txt").write_text("note\n", encoding="utf-8")
    started = runtime.start(RunRequest("read", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert any(e["kind"] == "run.tool" for e in payload["events"])
    tools = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"]
    assert tools[-1]["content"].strip() == "note"


def test_a_sub_agent_researches_read_only_and_reports_back(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "agent_spawn", "arguments": {"prompt": "what is in notes.txt?"}}]),
            # the sub-agent's own turns
            ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "notes.txt"}}]),
            ModelReply(text="notes.txt says hello"),
            # the parent again
            ModelReply(text="the sub-agent found: hello"),
        ],
    )
    (workspace / "notes.txt").write_text("hello\n", encoding="utf-8")
    started = runtime.start(RunRequest("research", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    sub_tools = [d["function"]["name"] for d in fake.calls[1]["tools"]]
    assert "fs_read" in sub_tools
    assert "fs_write" not in sub_tools and "shell_run" not in sub_tools and "agent_spawn" not in sub_tools
    parent_tool = [m for m in fake.calls[3]["messages"] if m["role"] == "tool"][-1]
    assert parent_tool["content"] == "notes.txt says hello"
    assert any(e["kind"] == "run.done" for e in payload["events"])


def test_the_run_announces_its_sandbox(tmp_path: Path) -> None:
    from faraday_ops.workbench import sandbox

    runtime, _fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply(text="ok")])
    started = runtime.start(RunRequest("hi", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    event = next(e for e in payload["events"] if e["kind"] == "run.context")
    expected = "workspace-write" if sandbox.available() else "off"
    assert event["data"]["sandbox"] == expected


def test_the_sandbox_can_be_turned_off_in_config(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(text="ok")], cfg={"workbench": {"runtime": {"sandbox": "off"}}}
    )
    started = runtime.start(RunRequest("hi", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    event = next(e for e in payload["events"] if e["kind"] == "run.context")
    assert event["data"]["sandbox"] == "off"


def test_a_provider_switch_is_recorded_on_the_run(tmp_path: Path) -> None:
    from faraday_ops.workbench.model import FakeModel, FallbackModel, ModelUnavailable

    class Down:
        model = "local-down"

        def chat(self, *args, **kwargs):
            raise ModelUnavailable("connection refused")

    backup = FakeModel([ModelReply(text="answered by the backup")])
    backup.model = "backup"
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [], model=FallbackModel([Down(), backup])
    )
    started = runtime.start(RunRequest("hi", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    switched = [e for e in payload["events"] if e["kind"] == "run.model_fallback"]
    assert switched and switched[0]["data"]["to"] == "backup"


def _sub_agent_replies():
    return [
        ModelReply(tool_calls=[{"name": "agent_spawn", "arguments": {"prompt": "read notes"}}], usage={"prompt": 10, "completion": 1}),
        ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "notes.txt"}}], usage={"prompt": 100, "completion": 5}),
        ModelReply(text="hello", usage={"prompt": 100, "completion": 5}),
        ModelReply(text="done", usage={"prompt": 10, "completion": 1}),
    ]


def test_sub_agent_steps_and_tokens_count_against_the_run(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(tmp_path, _sub_agent_replies())
    (workspace / "notes.txt").write_text("hello\n", encoding="utf-8")
    started = runtime.start(RunRequest("research", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    done = next(e for e in payload["events"] if e["kind"] == "run.done")["data"]
    assert done["steps"] == 4
    assert done["usage"] == {"prompt": 220, "completion": 12}
    sub_tools = [e for e in payload["events"] if e["kind"] == "run.tool" and e["data"].get("subagent")]
    assert [e["data"]["tool"] for e in sub_tools] == ["fs_read"]


def test_hooks_apply_inside_a_sub_agent(tmp_path: Path) -> None:
    import sys as _sys

    hook = tmp_path / "veto.py"
    hook.write_text(
        "import json, sys\n"
        "if json.load(sys.stdin)['tool_name'] == 'fs_read':\n"
        "    print('no reads', file=sys.stderr); sys.exit(2)\n",
        encoding="utf-8",
    )
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        _sub_agent_replies(),
        cfg={"hooks": {"pre_tool": [{"command": [_sys.executable, str(hook)]}]}},
    )
    (workspace / "notes.txt").write_text("hello\n", encoding="utf-8")
    started = runtime.start(RunRequest("research", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    sub_second_call = fake.calls[2]["messages"]
    tool = [m for m in sub_second_call if m["role"] == "tool"][-1]
    assert "no reads" in tool["content"]

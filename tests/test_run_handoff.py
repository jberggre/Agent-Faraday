"""The face shows Faraday working with another agent while it happens, not afterwards."""
from __future__ import annotations

from pathlib import Path

from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from tests.test_workbench_runtime import make_runtime, wait_for


def spawn(*rest):
    return [ModelReply(tool_calls=[{"name": "agent_spawn", "arguments": {"prompt": "look"}}]), *rest]


def kinds(payload):
    return [
        (e["kind"], e["data"].get("state") or e["data"].get("tool"))
        for e in payload["events"]
        if e["kind"] in {"run.handoff", "run.tool"}
    ]


def test_a_handover_is_announced_before_it_happens_and_ended_after(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        spawn(
            ModelReply(tool_calls=[{"name": "fs_list", "arguments": {"path": "."}}]),
            ModelReply(text="found"),
            ModelReply(text="done"),
        ),
    )
    started = runtime.start(RunRequest("research", str(workspace)))
    seen = kinds(wait_for(runtime, started["run_id"], {"succeeded"}))
    assert seen == [
        ("run.handoff", "started"),
        ("run.tool", "fs_list"),
        ("run.handoff", "done"),
        ("run.tool", "agent_spawn"),
    ]


def test_a_handover_that_breaks_still_ends(tmp_path: Path, monkeypatch) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(tmp_path, spawn(ModelReply(text="done")))

    def broken(*_args, **_kwargs):
        raise RuntimeError("the other agent broke")

    monkeypatch.setattr("faraday_ops.workbench.tools.ToolRegistry.call", broken)
    started = runtime.start(RunRequest("research", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    assert [s for k, s in kinds(payload) if k == "run.handoff"] == ["started", "done"]


def test_ordinary_tools_are_not_handovers(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(tool_calls=[{"name": "fs_list", "arguments": {"path": "."}}]), ModelReply(text="ok")]
    )
    started = runtime.start(RunRequest("look", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert "run.handoff" not in {e["kind"] for e in payload["events"]}

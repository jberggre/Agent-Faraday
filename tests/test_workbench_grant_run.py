"""Granting ordinary local actions for one run avoids repeated per-step prompts."""
from __future__ import annotations

import time
from pathlib import Path

from faraday_ops import budget
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore


def _make_runtime(tmp_path: Path, responses):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    store = WorkbenchStore(tmp_path / "workbench.db")
    bus = EventBus(store)
    runtime = AgentRuntime(
        {},
        store=store,
        bus=bus,
        model_factory=lambda _cfg, _agent: FakeModel(responses),
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "daemon_budget.json",
    )
    return runtime, workspace


def _wait_for(runtime: AgentRuntime, run_id: str, statuses: set[str], timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = runtime.inspect(run_id)
        if payload["run"]["status"] in statuses:
            return payload
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} did not reach {sorted(statuses)}: {runtime.inspect(run_id)}")


def test_grant_run_allows_remaining_local_writes_and_commands_in_same_turn(tmp_path: Path) -> None:
    runtime, workspace = _make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "a.txt", "content": "one\n"}}]),
            ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "b.txt", "content": "two\n"}}]),
            ModelReply(tool_calls=[{"name": "shell_run", "arguments": {"command": "echo ok"}}]),
            ModelReply(text="all done"),
            ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "c.txt", "content": "three\n"}}]),
            ModelReply(text="second done"),
        ],
    )
    started = runtime.start(RunRequest("create a and b then check", str(workspace)))
    run_id = started["run_id"]

    paused = _wait_for(runtime, run_id, {"awaiting_approval"})
    first = paused["approvals"][0]
    assert first["kind"] == "write"
    result = runtime.approve(run_id, first["id"], True, grant_run=True)
    assert result["grant_run"] is True

    finished = _wait_for(runtime, run_id, {"succeeded"})
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "one\n"
    assert (workspace / "b.txt").read_text(encoding="utf-8") == "two\n"
    assert len(finished["approvals"]) == 3
    assert finished["approvals"][1].get("auto") is True
    assert finished["approvals"][2].get("auto") is True
    assert "this turn" in finished["approvals"][1].get("auto_reason", "")

    # The turn-level grant never spills into a later turn in the same session.
    next_run = runtime.start(
        RunRequest("now write c", str(workspace), session_id=started["session_id"])
    )
    next_paused = _wait_for(runtime, next_run["run_id"], {"awaiting_approval"})
    assert next_paused["approvals"][0]["status"] == "pending"
    runtime.approve(next_run["run_id"], next_paused["approvals"][0]["id"], False)
    _wait_for(runtime, next_run["run_id"], {"cancelled", "failed", "succeeded"})


def test_grant_run_still_stops_and_asks_for_network_commands(tmp_path: Path) -> None:
    runtime, workspace = _make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "a.txt", "content": "one\n"}}]),
            ModelReply(tool_calls=[{"name": "shell_run", "arguments": {"command": "echo hi", "network": True}}]),
            ModelReply(text="done"),
        ],
    )
    started = runtime.start(RunRequest("write then network", str(workspace)))
    run_id = started["run_id"]

    first = _wait_for(runtime, run_id, {"awaiting_approval"})["approvals"][0]
    runtime.approve(run_id, first["id"], True, grant_run=True)

    # A network command is not covered by grant_run and must still ask.
    second_pause = _wait_for(runtime, run_id, {"awaiting_approval"})
    second = second_pause["approvals"][-1]
    assert second["status"] == "pending"
    assert second["network"] is True
    assert runtime.approve(run_id, second["id"], True, grant_run=True)["grant_run"] is False
    runtime.cancel(run_id)
    _wait_for(runtime, run_id, {"cancelled", "succeeded", "failed"})

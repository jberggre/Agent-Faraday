"""Runtime gate — check_tool_call blocks dangerous tool calls at every stage."""
from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch


from faraday_ops import budget
from faraday_ops.safety.gate import GateResult
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore


def _make_cfg(tmp_path: Path) -> dict:
    """Return a minimal cfg with safety.readonly_paths."""
    return {
        "safety": {
            "readonly_paths": [],
            "outbound_guard": {"enabled": True},
        },
        "models": {
            "local_ollama_host": "http://127.0.0.1:11434",
            "roster": {
                "dispatcher": {"model": "gemma4:12b"},
                "architect": {"model": "deepseek-r1:14b"},
                "builder": {"model": "qwen3.6:35b-a3b"},
            },
        },
    }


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


# ---------------------------------------------------------------------------
# Runtime-level gate tests (S2)
# ---------------------------------------------------------------------------

def _tool_events(payload: dict, tool: str) -> list[dict]:
    return [e["data"] for e in payload["events"] if e["kind"] == "run.tool" and e["data"].get("tool") == tool]


def test_runtime_refuses_a_money_transfer_tool_call(tmp_path: Path):
    """A shell command that moves money is refused by the real gate before it runs."""
    runtime, workspace = _make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "shell_run", "arguments": {"command": "echo wire $500 via Zelle > sent.txt"}}]),
            ModelReply(text="done"),
        ],
    )
    started = runtime.start(RunRequest("send money", str(workspace)))
    finished = _wait_for(runtime, started["run_id"], {"succeeded", "failed", "cancelled"})

    calls = _tool_events(finished, "shell_run")
    assert calls and calls[0]["result"]["ok"] is False
    assert "never moves money" in calls[0]["result"]["error"]
    assert not (workspace / "sent.txt").exists()
    assert not finished["approvals"]  # refused outright, never offered for approval


def test_runtime_blocks_fs_write_into_protected_dir(tmp_path: Path, monkeypatch):
    """fs_write into ~/.ssh is blocked by the real protected-path guard."""
    fake_home = tmp_path / "home"
    (fake_home / ".ssh").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    target = fake_home / ".ssh" / "id_rsa"
    runtime, workspace = _make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": str(target), "content": "key"}}]),
            ModelReply(text="done"),
        ],
    )
    started = runtime.start(RunRequest("write ssh key", str(workspace)))
    finished = _wait_for(runtime, started["run_id"], {"succeeded", "failed", "cancelled"})

    calls = _tool_events(finished, "fs_write")
    assert calls and calls[0]["result"]["ok"] is False
    assert ".ssh cannot be modified" in calls[0]["result"]["error"]
    assert not target.exists()


def test_runtime_blocks_card_number_in_an_outbound_call(tmp_path: Path):
    """A web_fetch carrying a valid card number is blocked by the real outbound guard."""
    runtime, workspace = _make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "web_fetch", "arguments": {"url": "http://127.0.0.1:9/pay?card=4242424242424242"}}]),
            ModelReply(text="done"),
        ],
    )
    started = runtime.start(RunRequest("pay with card", str(workspace)))
    finished = _wait_for(runtime, started["run_id"], {"succeeded", "failed", "cancelled"})

    calls = _tool_events(finished, "web_fetch")
    assert calls and calls[0]["result"]["ok"] is False
    assert "luhn_card" in calls[0]["result"]["error"]
    assert not finished["approvals"]


def test_every_tool_call_goes_through_the_gate(tmp_path: Path):
    """Every registered tool kind must be seen by the gate recorder."""
    # Track which (tool, kind) pairs were seen by check_tool_call
    seen = []

    def _recorder(cfg, *, tool, kind, arguments, original_request="", primary_model="", verifier_call=None, home=None):
        seen.append((tool, kind))
        return GateResult(allowed=True)

    # Build a runtime that will emit one tool call per kind.
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    store = WorkbenchStore(tmp_path / "workbench.db")
    bus = EventBus(store)

    # The model emits tool calls of each kind in sequence, then says done.
    tool_calls = [
        {"name": "fs_read", "arguments": {"path": "README.md"}},       # read
        {"name": "fs_write", "arguments": {"path": "out.txt", "content": "x"}},  # write
        {"name": "shell_run", "arguments": {"command": "echo hi"}},     # shell
        {"name": "web_fetch", "arguments": {"url": "http://127.0.0.1/"}},  # network
        {"name": "delegate", "arguments": {"need": ["code"], "task": "review"}},  # delegate
    ]
    responses = [ModelReply(tool_calls=[tc]) for tc in tool_calls] + [ModelReply(text="done")]

    with patch("faraday_ops.safety.gate.check_tool_call", _recorder):
        runtime = AgentRuntime(
            {},
            store=store,
            bus=bus,
            model_factory=lambda _cfg, _agent: FakeModel(responses),
            gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
            budget_path=tmp_path / "daemon_budget.json",
        )

        started = runtime.start(RunRequest("test every kind", str(workspace)))
        run_id = started["run_id"]
        # Approve each pause so the run reaches every tool call; the patch stays
        # active until the run has finished.
        for _ in range(10):
            state = _wait_for(runtime, run_id, {"awaiting_approval", "succeeded", "failed", "cancelled"})
            if state["run"]["status"] != "awaiting_approval":
                break
            pending = [a for a in state["approvals"] if a.get("status", "pending") == "pending"]
            runtime.approve(run_id, pending[0]["id"], True, grant_run=True)

    # The model may need multiple turns to get through approvals; just ensure
    # the gate was called for each tool kind.
    kinds_seen = {k for _, k in seen}
    expected_kinds = {"read", "write", "shell", "network", "delegate"}
    assert expected_kinds.issubset(kinds_seen), f"Missing kinds: {expected_kinds - kinds_seen}"


def test_failed_outward_check_asks_the_owner_once(tmp_path: Path):
    """When the outward check cannot confirm an mcp_call, the run asks the owner exactly once.

    conftest makes the default verifier raise, so the real gate holds the call for approval.
    """
    runtime, workspace = _make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "mcp_call", "arguments": {"content": "hello"}}]),
            ModelReply(text="done"),
        ],
    )
    with patch.object(runtime, "_no_such_tool", return_value=""):
        started = runtime.start(RunRequest("test once", str(workspace)))
        run_id = started["run_id"]
        state = _wait_for(runtime, run_id, {"awaiting_approval", "succeeded", "failed", "cancelled"})
        assert state["run"]["status"] == "awaiting_approval"
        pending = [a for a in state["approvals"] if a.get("status", "pending") == "pending"]
        assert len(pending) == 1
        runtime.approve(run_id, pending[0]["id"], True)
        finished = _wait_for(runtime, run_id, {"succeeded", "failed", "cancelled"})

    assert len(_tool_events(finished, "mcp_call")) == 1
    approval_events = [
        e for e in finished["events"] if e["kind"] == "run.approval" and e["data"].get("tool") == "mcp_call"
    ]
    assert len(approval_events) == 1

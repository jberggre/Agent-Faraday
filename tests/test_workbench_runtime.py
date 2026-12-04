from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from faraday_ops import budget, session, sprint
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import (
    FakeModel,
    ModelCancelled,
    ModelError,
    ModelReply,
    OllamaModel,
)
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore


class BlockingModel:
    def __init__(self) -> None:
        self.entered = threading.Event()

    def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
        del on_delta
        self.entered.set()
        while should_cancel is None or not should_cancel():
            time.sleep(0.01)
        raise ModelCancelled("cancelled in the fake model")


class GateModel:
    """One write tool call, then block until the test releases the second turn."""

    def __init__(self) -> None:
        self.waiting = threading.Event()
        self.released = threading.Event()
        self.calls = 0

    def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
        del on_delta
        self.calls += 1
        if self.calls == 1:
            return ModelReply(
                tool_calls=[
                    {
                        "name": "fs_write",
                        "arguments": {"path": "gate.txt", "content": "written\n"},
                    }
                ]
            )
        self.waiting.set()
        while not self.released.wait(0.01):
            if should_cancel is not None and should_cancel():
                raise ModelCancelled("cancelled while the gate was closed")
        return ModelReply(text="gate released")


def make_runtime(tmp_path: Path, responses, *, model=None, **kwargs):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    store = WorkbenchStore(tmp_path / "workbench.db")
    bus = EventBus(store)
    fake = model or FakeModel(responses)
    kwargs.setdefault(
        "gpu_sampler",
        lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
    )
    kwargs.setdefault("budget_path", tmp_path / "daemon_budget.json")
    runtime = AgentRuntime(
        kwargs.pop("cfg", {}),
        store=store,
        bus=bus,
        model_factory=lambda _cfg, _agent: fake,
        **kwargs,
    )
    return runtime, fake, workspace, store, bus


def wait_for(
    runtime: AgentRuntime, run_id: str, statuses: set[str], timeout: float = 5.0
) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = runtime.inspect(run_id)
        if payload["run"]["status"] in statuses:
            return payload
        time.sleep(0.02)
    raise AssertionError(
        f"run {run_id} did not reach {sorted(statuses)}: {runtime.inspect(run_id)}"
    )


def test_read_run_streams_ordered_events_and_persists_the_session(
    tmp_path: Path,
) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(
                tool_calls=[{"name": "fs_read", "arguments": {"path": "note.txt"}}]
            ),
            ModelReply(text="finished"),
        ],
    )
    (workspace / "note.txt").write_text("hello from the workspace\n", encoding="utf-8")
    started = runtime.start(RunRequest("read the note", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    events = payload["events"]
    assert [event["seq"] for event in events] == sorted(
        event["seq"] for event in events
    )
    assert {"run.started", "run.tool", "run.delta", "run.done"} <= {
        event["kind"] for event in events
    }
    tool = next(event for event in events if event["kind"] == "run.tool")
    assert "hello from the workspace" in tool["data"]["result"]["output"]
    record = session.load_session(started["session_id"])
    assert record["transcript"][-1] == {"role": "assistant", "content": "finished"}
    replayed = runtime.stream_events(started["run_id"], 0)
    kinds = [event["kind"] for event in replayed]
    assert kinds[-1] == "run.done"
    assert list(runtime.stream_events(started["run_id"], events[-1]["id"])) == []


def test_resumed_session_sends_prior_turns_without_duplicating_the_prompt(
    tmp_path: Path,
) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(text="second answer")]
    )
    session_id = session.new_session_id()
    session.save_session(
        {
            "id": session_id,
            "cwd": str(workspace),
            "created_at": "2026-11-24T00:00:00+00:00",
            "transcript": [
                {"role": "user", "content": "first question"},
                {"role": "assistant", "content": "first answer"},
            ],
        }
    )
    started = runtime.start(
        RunRequest("follow up", str(workspace), session_id=session_id)
    )
    assert started["session_id"] == session_id
    wait_for(runtime, started["run_id"], {"succeeded"})

    sent = fake.calls[0]["messages"]
    assert sent[0]["role"] == "system"
    assert sent[1] == {"role": "user", "content": "first question"}
    assert sent[2] == {"role": "assistant", "content": "first answer"}
    assert sent[3]["role"] == "user"
    assert sent[3]["content"].endswith("follow up")
    assert (
        sum("follow up" in str(message.get("content") or "") for message in sent) == 1
    )


def test_write_waits_for_single_use_approval(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    # A run changes an existing file only after reading it.
                    {"name": "fs_read", "arguments": {"path": "made.txt"}},
                    {
                        "name": "fs_write",
                        "arguments": {"path": "made.txt", "content": "after\n"},
                    },
                ]
            ),
            ModelReply(text="wrote it"),
        ],
    )
    (workspace / "made.txt").write_text("before\n", encoding="utf-8")
    started = runtime.start(RunRequest("write a file", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    assert (workspace / "made.txt").read_text(encoding="utf-8") == "before\n"
    approval = waiting["approvals"][0]
    assert approval["status"] == "pending"
    assert approval["tool"] == "fs_write"
    assert "+after" in approval["diff"]
    runtime.approve(started["run_id"], approval["id"], True)
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert (workspace / "made.txt").read_text(encoding="utf-8") == "after\n"
    assert any(event["kind"] == "run.done" for event in payload["events"])
    with pytest.raises(WorkbenchError) as error:
        runtime.approve(started["run_id"], approval["id"], True)
    assert error.value.status == 409


def test_ollama_adapter_converts_tool_arguments_to_objects(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            return iter([b'{"message":{"content":"ok"},"done":true}\n'])

    def fake_urlopen(request, timeout=None):
        del timeout
        captured["payload"] = json.loads(request.data)
        return Response()

    monkeypatch.setattr(
        "faraday_ops.workbench.model.urllib.request.urlopen", fake_urlopen
    )
    cfg = {
        "models": {
            "local_ollama_host": "http://127.0.0.1:11434",
            "roster": {"builder": {"model": "test-model"}},
        }
    }
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {
                        "name": "fs_write",
                        "arguments": json.dumps(
                            {"path": "made.txt", "content": "after\n"}
                        ),
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call-1",
            "name": "fs_write",
            "content": "wrote 6 bytes to made.txt",
        },
    ]
    reply = OllamaModel(cfg).chat(messages, [])

    assert reply.text == "ok"
    function = captured["payload"]["messages"][0]["tool_calls"][0]["function"]
    assert function["arguments"] == {"path": "made.txt", "content": "after\n"}
    assert captured["payload"]["messages"][0]["tool_calls"][0]["id"] == "call-1"
    assert messages[0]["tool_calls"][0]["function"]["arguments"].startswith('{"path"')


def test_approval_returns_the_run_to_running(tmp_path: Path) -> None:
    model = GateModel()
    runtime, _fake, workspace, _store, _bus = make_runtime(tmp_path, [], model=model)
    started = runtime.start(RunRequest("write through the gate", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    runtime.approve(started["run_id"], waiting["approvals"][0]["id"], True)
    assert model.waiting.wait(timeout=2)
    assert runtime.inspect(started["run_id"])["run"]["status"] == "running"
    model.released.set()
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert payload["run"]["status"] == "succeeded"
    assert (workspace / "gate.txt").read_text(encoding="utf-8") == "written\n"


def test_denied_approval_fails_and_leaves_files_untouched(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    # A run changes an existing file only after reading it.
                    {"name": "fs_read", "arguments": {"path": "made.txt"}},
                    {
                        "name": "fs_write",
                        "arguments": {"path": "made.txt", "content": "after\n"},
                    },
                ]
            )
        ],
    )
    (workspace / "made.txt").write_text("before\n", encoding="utf-8")
    started = runtime.start(RunRequest("write a file", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    runtime.approve(started["run_id"], waiting["approvals"][0]["id"], False)
    # The owner chose to stop: the run is stopped, not failed, and says why in plain words.
    payload = wait_for(runtime, started["run_id"], {"cancelled", "failed"})
    assert payload["run"]["status"] == "cancelled"
    terminal = next(
        event for event in payload["events"] if event["kind"] == "run.cancelled"
    )
    assert terminal["data"]["reason"] == "you said not now"
    assert (workspace / "made.txt").read_text(encoding="utf-8") == "before\n"


def test_expired_approval_fails_without_writing(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    # A run changes an existing file only after reading it.
                    {"name": "fs_read", "arguments": {"path": "made.txt"}},
                    {
                        "name": "fs_write",
                        "arguments": {"path": "made.txt", "content": "after\n"},
                    },
                ]
            )
        ],
        approval_timeout_s=0.2,
    )
    started = runtime.start(RunRequest("write a file", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"failed"})
    assert payload["run"]["status"] == "failed"
    terminal = next(
        event for event in payload["events"] if event["kind"] == "run.failed"
    )
    assert "approval_expired" in terminal["data"]["reason"]
    assert not (workspace / "made.txt").exists()


def test_cancel_is_prompt_and_idempotent(tmp_path: Path) -> None:
    model = BlockingModel()
    runtime, _fake, workspace, _store, _bus = make_runtime(tmp_path, [], model=model)
    started = runtime.start(RunRequest("wait", str(workspace)))
    assert model.entered.wait(timeout=2)
    began = time.monotonic()
    first = runtime.cancel(started["run_id"])
    elapsed = time.monotonic() - began
    second = runtime.cancel(started["run_id"])
    assert first["ok"] is True and second["ok"] is True
    assert elapsed < 2.0
    assert runtime.inspect(started["run_id"])["run"]["status"] == "cancelled"
    assert runtime._controls == {}


def test_cancel_stops_a_running_tool_process(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    {
                        "name": "shell_run",
                        "arguments": {
                            "argv": [
                                sys.executable,
                                "-c",
                                "import time; time.sleep(30)",
                            ]
                        },
                    }
                ]
            ),
            ModelReply(text="should not arrive"),
        ],
    )
    started = runtime.start(RunRequest("run a long command", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    runtime.approve(started["run_id"], waiting["approvals"][0]["id"], True)
    time.sleep(0.2)
    began = time.monotonic()
    runtime.cancel(started["run_id"])
    assert time.monotonic() - began < 2.0
    assert runtime.inspect(started["run_id"])["run"]["status"] == "cancelled"
    assert runtime._controls == {}


def test_runtime_budget_ends_a_slow_model_turn(tmp_path: Path) -> None:
    class SlowModel:
        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            time.sleep(0.4)
            return ModelReply(text="too late")

    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [], model=SlowModel(), runtime_s=0.1
    )
    started = runtime.start(RunRequest("slow", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"failed"})
    terminal = next(
        event for event in payload["events"] if event["kind"] == "run.failed"
    )
    assert "runtime budget" in terminal["data"]["reason"]


def test_step_budget_is_enforced(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(
                tool_calls=[{"name": "fs_read", "arguments": {"path": "note.txt"}}]
            )
        ],
        max_steps=1,
    )
    (workspace / "note.txt").write_text("x", encoding="utf-8")
    started = runtime.start(RunRequest("loop", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"failed"})
    terminal = next(
        event for event in payload["events"] if event["kind"] == "run.failed"
    )
    assert "step budget" in terminal["data"]["reason"]


def test_gate_b_disposable_workspace_contains_every_write(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    {
                        "name": "fs_write",
                        "arguments": {"path": "safe.txt", "content": "inside\n"},
                    }
                ]
            ),
            ModelReply(
                tool_calls=[
                    {
                        "name": "fs_write",
                        "arguments": {
                            "path": "../outside.txt",
                            "content": "escaping\n",
                        },
                    }
                ]
            ),
            ModelReply(text="done"),
        ],
    )
    outside = tmp_path / "outside.txt"
    outside.write_text("outside stays\n", encoding="utf-8")
    started = runtime.start(RunRequest("make a disposable change", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    runtime.approve(started["run_id"], waiting["approvals"][0]["id"], True)
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert (workspace / "safe.txt").read_text(encoding="utf-8") == "inside\n"
    assert outside.read_text(encoding="utf-8") == "outside stays\n"
    assert any(
        event["kind"] == "run.tool" and event["data"]["result"]["ok"] is False
        for event in payload["events"]
    )


def test_all_mutating_tools_wait_for_approval(tmp_path: Path) -> None:
    cases = [
        ("shell_run", {"argv": [sys.executable, "-c", "print('approved')"]}),
        ("test_run", {"check": "compileall"}),
        ("fs_patch", {"path": "patch.txt", "old": "before", "new": "after"}),
        ("mcp_call", {"tool": "not-registered", "arguments": {}}),
    ]
    for name, args in cases:
        runtime, _fake, workspace, _store, _bus = make_runtime(
            tmp_path / name,
            [
                ModelReply(
                    tool_calls=(
                        [{"name": "fs_read", "arguments": {"path": "patch.txt"}}]
                        if name == "fs_patch"
                        else []
                    )
                    + [{"name": name, "arguments": args}]
                ),
                ModelReply(text="done"),
            ],
            mcp=SimpleNamespace(knows=lambda _n: True, call_by_tool=lambda *_a, **_k: {"success": True, "result": {}}),
        )
        if name == "fs_patch":
            (workspace / "patch.txt").write_text("before\n", encoding="utf-8")
        started = runtime.start(RunRequest("mutate", str(workspace)))
        waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
        assert waiting["run"]["status"] == "awaiting_approval"
        if name == "fs_patch":
            assert (workspace / "patch.txt").read_text(encoding="utf-8") == "before\n"
        runtime.approve(started["run_id"], waiting["approvals"][0]["id"], True)
        wait_for(runtime, started["run_id"], {"succeeded", "failed"})
        if name == "fs_patch":
            assert (workspace / "patch.txt").read_text(encoding="utf-8") == "after\n"


def test_one_run_owns_a_workspace_at_a_time(tmp_path: Path) -> None:
    class SlowModel:
        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            time.sleep(0.4)
            return ModelReply(text="done")

    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [], model=SlowModel(), runtime_s=2
    )
    first = runtime.start(RunRequest("first", str(workspace)))
    with pytest.raises(WorkbenchError) as error:
        runtime.start(RunRequest("second", str(workspace)))
    assert error.value.status == 409
    runtime.cancel(first["run_id"])


def test_run_holds_the_interactive_gpu_lease_and_refuses_a_second_workspace(
    tmp_path: Path,
) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    {
                        "name": "fs_write",
                        "arguments": {"path": "held.txt", "content": "x"},
                    }
                ]
            )
        ],
    )
    other = tmp_path / "other"
    other.mkdir()
    started = runtime.start(RunRequest("hold the gpu", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    held = sprint.read_lease(runtime._gpu_lease_path)
    assert held is not None
    assert held["owner"] == sprint.INTERACTIVE

    with pytest.raises(WorkbenchError) as error:
        runtime.start(RunRequest("second workspace", str(other)))
    assert error.value.status == 409
    assert error.value.code == "gpu_busy"

    runtime.approve(started["run_id"], waiting["approvals"][0]["id"], False)
    wait_for(runtime, started["run_id"], {"cancelled"})
    deadline = time.monotonic() + 2.0
    while (
        sprint.read_lease(runtime._gpu_lease_path) is not None
        and time.monotonic() < deadline
    ):
        time.sleep(0.01)
    assert sprint.read_lease(runtime._gpu_lease_path) is None


def test_exhausted_daily_budget_refuses_a_run_before_the_model(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [])
    state = budget.empty_state(budget.local_day({}))
    state["minutes"] = budget.daily_cap({})
    budget.save_state({}, state, path=runtime._budget_path)

    started = runtime.start(RunRequest("spend the last minute", str(workspace)))

    assert started["run"]["status"] == "failed"
    assert "already spent today" in started["run"]["reason"]
    assert started["run"]["budget"]["allowed"] is False
    assert fake.calls == []
    assert sprint.read_lease(runtime._gpu_lease_path) is None


def test_hot_gpu_refuses_a_run_with_the_daemon_reason(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [],
        gpu_sampler=lambda: budget.GpuSample(util_pct=5, temp_c=90, measured=True),
    )

    started = runtime.start(RunRequest("do not cook the card", str(workspace)))

    assert started["run"]["status"] == "failed"
    assert "90C" in started["run"]["reason"]
    assert "start ceiling" in started["run"]["reason"]
    assert started["run"]["budget"]["allowed"] is False
    assert fake.calls == []


def test_a_workbench_turn_records_usage_in_the_daemon_budget_store(
    tmp_path: Path,
) -> None:
    class SlowModel:
        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            time.sleep(0.12)
            return ModelReply(text="done")

    def record(cfg, **kwargs):
        kwargs.pop("seconds", None)
        return budget.record_sample(cfg, seconds=60, **kwargs)

    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [],
        model=SlowModel(),
        gpu_sampler=lambda: budget.GpuSample(util_pct=100, temp_c=50, measured=True),
        gpu_record=record,
        gpu_sample_s=0.02,
    )
    started = runtime.start(RunRequest("account for this turn", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})

    stored = budget.load_state({}, path=runtime._budget_path)
    assert stored["minutes"] > 0
    assert payload["run"]["budget"]["minutes"] > 0
    assert payload["run"]["budget"]["run_minutes"] > 0
    terminal = next(event for event in payload["events"] if event["kind"] == "run.done")
    assert terminal["data"]["budget"]["minutes"] == payload["run"]["budget"]["minutes"]


def test_runtime_budget_caps_an_approval_wait(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    {
                        "name": "fs_write",
                        "arguments": {"path": "made.txt", "content": "x"},
                    }
                ]
            )
        ],
        approval_timeout_s=5.0,
        runtime_s=0.2,
    )
    started = runtime.start(RunRequest("wait for approval", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"failed"})
    terminal = next(
        event for event in payload["events"] if event["kind"] == "run.failed"
    )
    assert "runtime budget" in terminal["data"]["reason"]
    assert not (workspace / "made.txt").exists()


def test_model_adapter_reads_configuration_and_refuses_a_bad_host() -> None:
    cfg = {
        "models": {
            "local_ollama_host": "http://127.0.0.1:11434",
            "roster": {"builder": {"model": "configured-model"}},
        }
    }
    assert OllamaModel(cfg).model == "configured-model"
    bad = {
        "models": {
            "local_ollama_host": "ftp://not-http",
            "roster": {"builder": {"model": "x"}},
        }
    }
    with pytest.raises(ModelError):
        OllamaModel(bad)


def test_yolo_and_unconfigured_models_are_named_refusals(tmp_path: Path) -> None:
    with pytest.raises(WorkbenchError) as error:
        RunRequest.from_body(
            {"prompt": "x", "workspace": str(tmp_path), "perms": "yolo"}
        )
    assert error.value.code == "invalid_permissions"
    with pytest.raises(ModelError):
        OllamaModel({})
    runtime = AgentRuntime(
        {},
        store=WorkbenchStore(tmp_path / "workbench.db"),
        model_factory=lambda _cfg, _agent: (_ for _ in ()).throw(
            ModelError("not configured")
        ),
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "daemon_budget.json",
    )
    with pytest.raises(WorkbenchError) as error:
        runtime.start(RunRequest("x", str(tmp_path)))
    assert error.value.status == 503
    assert "not configured" in error.value.message


def test_runtime_startup_fails_runs_left_by_a_previous_process(tmp_path: Path) -> None:
    store = WorkbenchStore(tmp_path / "workbench.db")
    store.migrate()
    store.create_run("run-old", status="running", owner_pid=999999)
    AgentRuntime({}, store=store, model_factory=lambda _cfg, _agent: FakeModel([]))
    run = store.run("run-old")
    assert run is not None
    assert run["status"] == "failed"
    assert run["heartbeat_at"]


def test_a_skipped_approval_tells_the_model_and_the_run_continues(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    {"name": "fs_read", "arguments": {"path": "made.txt"}},
                    {"name": "fs_write", "arguments": {"path": "made.txt", "content": "after\n"}},
                ]
            ),
            ModelReply(text="not changed; needs your approval"),
        ],
    )
    (workspace / "made.txt").write_text("before\n", encoding="utf-8")
    started = runtime.start(RunRequest("write a file", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    runtime.approve(started["run_id"], waiting["approvals"][0]["id"], "skip")
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert payload["run"]["status"] == "succeeded"
    assert (workspace / "made.txt").read_text(encoding="utf-8") == "before\n"
    assert "declined" in fake.calls[1]["messages"][-1]["content"]


def _capture_ollama_payload(monkeypatch, cfg) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            return iter([b'{"message":{"content":"ok"},"done":true}\n'])

    def fake_urlopen(request, timeout=None):
        del timeout
        captured["payload"] = json.loads(request.data)
        return Response()

    monkeypatch.setattr("faraday_ops.workbench.model.urllib.request.urlopen", fake_urlopen)
    OllamaModel(cfg).chat([{"role": "user", "content": "hi"}], [])
    return captured["payload"]


def test_the_rosters_think_setting_reaches_ollama(monkeypatch) -> None:
    base = {"local_ollama_host": "http://127.0.0.1:11434"}
    off = {"models": {**base, "roster": {"builder": {"model": "m", "think": False}}}}
    assert _capture_ollama_payload(monkeypatch, off)["think"] is False
    unset = {"models": {**base, "roster": {"builder": {"model": "m"}}}}
    assert "think" not in _capture_ollama_payload(monkeypatch, unset)
    override = {**off, "workbench": {"runtime": {"think": True}}}
    assert _capture_ollama_payload(monkeypatch, override)["think"] is True


def test_the_system_prompt_asks_for_a_report_not_the_working(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply(text="done")])
    started = runtime.start(RunRequest("say done", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    system = fake.calls[0]["messages"][0]["content"]
    assert "never narrate re-checking" in system and "did not verify" in system


def _read(path: str) -> ModelReply:
    return ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": path}}])


def test_a_spent_step_budget_still_returns_a_report(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, [_read("a.txt"), _read("a.txt"), ModelReply(text="VERIFIED: a.txt is missing")], max_steps=2
    )
    started = runtime.start(RunRequest("look around", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"failed"})
    terminal = next(e for e in payload["events"] if e["kind"] == "run.failed")
    assert "step budget spent" in terminal["data"]["reason"]
    assert terminal["data"]["text"] == "VERIFIED: a.txt is missing"
    last = fake.calls[-1]
    assert last["tools"] == [] and "step budget is spent" in last["messages"][-1]["content"]


def test_repeating_a_failing_tool_is_called_out_and_then_ended_with_a_report(tmp_path: Path) -> None:
    replies = [_read("missing.txt") for _ in range(8)] + [ModelReply(text="it never existed")]
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies, max_steps=30)
    started = runtime.start(RunRequest("read it", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"failed"})
    terminal = next(e for e in payload["events"] if e["kind"] == "run.failed")
    assert terminal["data"]["reason"].startswith("tool_loop: fs_read failed 8 times")
    assert terminal["data"]["text"] == "it never existed"
    tool_msgs = [m["content"] for m in fake.calls[3]["messages"] if m.get("role") == "tool"]
    assert "loop guard" not in tool_msgs[0] and "loop guard" in tool_msgs[2]


def test_a_success_resets_the_failure_streak(tmp_path: Path) -> None:
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace" / "ok.txt").write_text("hi\n")
    replies = [_read("x"), _read("x"), _read("ok.txt"), _read("x"), _read("x"), ModelReply(text="done")]
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path / "t", replies)
    (workspace / "ok.txt").write_text("hi\n")
    started = runtime.start(RunRequest("go", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert payload["run"]["status"] == "succeeded"
    assert not any("loop guard" in str(m.get("content")) for c in fake.calls for m in c["messages"])


def test_repeated_successful_calls_with_different_arguments_stop_with_a_report(tmp_path: Path) -> None:
    replies = [
        ModelReply(
            tool_calls=[
                {"name": "fs_read", "arguments": {"path": f"{name}.txt"}}
            ]
        )
        for name in ("a", "b", "c", "a", "b", "c", "a", "b")
    ]
    replies.append(ModelReply(text="these calls found nothing new"))
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, replies, max_steps=30
    )
    for name in ("a.txt", "b.txt", "c.txt"):
        (workspace / name).write_text("the same content, nothing new in here at all\n")
    started = runtime.start(RunRequest("read the small files", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"failed"})
    terminal = next(
        event for event in payload["events"] if event["kind"] == "run.failed"
    )
    assert terminal["data"]["reason"].startswith("tool_loop: fs_read repeated")
    assert terminal["data"]["text"] == "these calls found nothing new"
    assert fake.calls[-1]["tools"] == []


def test_the_prompt_says_the_working_directory_is_the_workspace_root(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply(text="ok")])
    started = runtime.start(RunRequest("hi", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    assert "working directory is the workspace root" in fake.calls[0]["messages"][0]["content"]


def test_many_identical_short_results_are_scaffolding_not_a_loop(tmp_path: Path) -> None:
    """Ten identical one-word results in a row must not stop a run."""
    replies = [
        ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": f"f{i}.txt"}}])
        for i in range(10)
    ]
    replies.append(ModelReply(text="all ten read"))
    runtime, _fake, workspace, _store, _bus = make_runtime(tmp_path, replies, max_steps=30)
    for i in range(10):
        (workspace / f"f{i}.txt").write_text("ok\n")
    started = runtime.start(RunRequest("read ten tiny files", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    assert payload["run"]["status"] == "succeeded", payload["run"]


def test_the_system_prompt_sets_commit_and_report_discipline(tmp_path: Path) -> None:
    """Measured 2026-11-27: Faraday swapped in an easier check when a step named a
    path it could not read, and could not commit because its prompt forbade it."""
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply(text="ok")])
    started = runtime.start(RunRequest("hello", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    system = fake.calls[0]["messages"][0]["content"]
    assert "Never commit" not in system
    assert "git_commit tool" in system and "only when the task asks" in system
    assert "done, blocked or skipped" in system
    assert "never swap in a different check" in system


def _approve_shell(runtime, run_id):
    """Wait for and approve the next shell_run approval."""
    # Poll until we find a pending approval
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        payload = runtime.inspect(run_id)
        status = payload["run"]["status"]
        if status in ("succeeded", "failed", "cancelled"):
            raise AssertionError(
                f"run {run_id} ended with {status} before approval"
            )
        pending = [
            a for a in payload.get("approvals", [])
            if a["status"] == "pending"
        ]
        if pending:
            runtime.approve(run_id, pending[0]["id"], True)
            return
        time.sleep(0.05)


def test_shell_run_exits_nonzero_does_not_count_toward_loop_guard(tmp_path: Path) -> None:
    """Six consecutive shell_run calls that run and exit 1 must not trigger the loop guard.

    The command starts, runs, and exits non-zero — that is information, not a
    failure to execute. After six such calls the run should still reach its final
    text reply without any [loop guard note] in tool results.
    """
    replies = [
        ModelReply(
            tool_calls=[
                {
                    "name": "shell_run",
                    "arguments": {"script": f"echo case-{i}; exit 1"},
                }
            ]
        )
        for i in range(6)
    ]
    replies.append(ModelReply(text="all six ran and exited non-zero; done"))
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies, max_steps=30)
    started = runtime.start(RunRequest("six red tests", str(workspace)))
    for _ in range(6):
        _approve_shell(runtime, started["run_id"])
    payload = wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    assert payload["run"]["status"] == "succeeded"
    # No [loop guard note] should appear in any tool result
    for call in fake.calls:
        for msg in call["messages"]:
            if msg.get("role") == "tool":
                assert "[loop guard" not in str(msg.get("content", "")), (
                    f"unexpected loop guard note in: {msg['content'][:200]}"
                )


def test_start_failures_do_count_toward_loop_guard(tmp_path: Path) -> None:
    """Three consecutive shell_run calls that cannot start DO append the loop-guard note on the third."""
    replies = [
        ModelReply(
            tool_calls=[
                {
                    "name": "shell_run",
                    "arguments": {"argv": ["/nonexistent/binary"]},
                }
            ]
        )
        for _ in range(3)
    ]
    replies.append(ModelReply(text="done after guard"))
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies, max_steps=30)
    started = runtime.start(RunRequest("start failures", str(workspace)))
    for _ in range(3):
        _approve_shell(runtime, started["run_id"])
    wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    # The third call should have a loop guard note
    tool_msgs = [
        m["content"] for c in fake.calls for m in c["messages"] if m.get("role") == "tool"
    ]
    assert any("[loop guard" in str(msg) for msg in tool_msgs), (
        f"expected loop guard note; got: {tool_msgs}"
    )


def test_eight_start_failures_ends_with_wrap_up_report(tmp_path: Path) -> None:
    """Eight consecutive start-failures end the run with the wrap-up report as the existing tests for LOOP_STOP expect."""
    replies = [
        ModelReply(
            tool_calls=[
                {
                    "name": "shell_run",
                    "arguments": {"argv": ["/nonexistent/binary"]},
                }
            ]
        )
        for _ in range(8)
    ]
    # The wrap-up call needs a reply so the model can produce text
    replies.append(ModelReply(text="wrap-up report"))
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies, max_steps=30)
    started = runtime.start(RunRequest("eight start failures", str(workspace)))
    for _ in range(8):
        _approve_shell(runtime, started["run_id"])
    payload = wait_for(runtime, started["run_id"], {"failed"})
    terminal = next(e for e in payload["events"] if e["kind"] == "run.failed")
    assert terminal["data"]["reason"].startswith("tool_loop: shell_run failed 8 times")
    # The wrap-up text should be present
    assert terminal["data"]["text"] == "wrap-up report"


# ---------------------------------------------------------------------------
# J3 — FARADAY_MODEL support in runtime.start / _effective_model
# ---------------------------------------------------------------------------


def test_FARADAY_MODEL_is_used_when_request_has_no_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When FARADAY_MODEL is set and the request has no model, the run uses it."""
    monkeypatch.setenv("FARADAY_MODEL", "ollama:gemma4:12b")
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply(text="done")])
    started = runtime.start(RunRequest("use env model", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    assert payload["run"]["status"] == "succeeded"
    # The model name should appear in the run's chat_spec / provider info
    assert any(
        "gemma4:12b" in str(item.get("data", ""))
        for item in payload["events"]
    ), f"expected gemma4:12b in events: {payload['events']}"


def test_request_model_wins_over_FARADAY_MODEL(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A request that names its own model overrides FARADAY_MODEL."""
    monkeypatch.setenv("FARADAY_MODEL", "ollama:gemma4:12b")
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply(text="done")])
    started = runtime.start(RunRequest("use request model", str(workspace), model="openai:gpt-5"))
    payload = wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    assert payload["run"]["status"] == "succeeded"
    # The run should reference gpt-5, not gemma4:12b
    assert any(
        "gpt-5" in str(item.get("data", ""))
        for item in payload["events"]
    ), f"expected gpt-5 in events: {payload['events']}"


def test_unset_FARADAY_MODEL_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When FARADAY_MODEL is unset the run behaves normally (no model pinning)."""
    monkeypatch.delenv("FARADAY_MODEL", raising=False)
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply(text="done")])
    started = runtime.start(RunRequest("normal run", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    assert payload["run"]["status"] == "succeeded"



def test_red_test_call_neither_counts_nor_resets_streak(tmp_path: Path) -> None:
    """Seven start-failures with a red test in the middle do not stop the run.

    The red call (ran and exited non-zero) neither counts toward the streak nor
    resets it: two start-failures, one red test, then five more make seven, which
    is under LOOP_STOP, so the run reaches its final reply.
    """
    start_failure = ModelReply(
        tool_calls=[{"name": "shell_run", "arguments": {"argv": ["/nonexistent/binary"]}}]
    )
    red = ModelReply(tool_calls=[{"name": "shell_run", "arguments": {"script": "echo red; exit 1"}}])
    replies = [start_failure, start_failure, red, *([start_failure] * 5), ModelReply(text="all done")]
    runtime, _fake, workspace, _store, _bus = make_runtime(tmp_path, replies, max_steps=30)
    started = runtime.start(RunRequest("seven start failures and one red test", str(workspace)))
    for _ in range(8):
        _approve_shell(runtime, started["run_id"])
    payload = wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    assert payload["run"]["status"] == "succeeded", payload["run"]


def _budget_notes(fake) -> dict[int, str]:
    """Step number (1-based) to the budget note the model saw on that step's result."""
    seen = [m for m in fake.calls[-1]["messages"] if m.get("role") == "tool"]
    return {
        index: message["content"].splitlines()[-1]
        for index, message in enumerate(seen, start=1)
        if "[budget:" in message["content"]
    }


def _run_reads(tmp_path: Path, max_steps: int):
    replies = [
        ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": f"file{i}.txt"}}])
        for i in range(max_steps - 1)
    ] + [ModelReply(text="done")]
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies, max_steps=max_steps)
    for i in range(max_steps - 1):
        (workspace / f"file{i}.txt").write_text(f"content {i}\n", encoding="utf-8")
    started = runtime.start(RunRequest("budget test", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    return fake


def test_the_model_is_told_at_75_percent_and_again_when_one_step_remains(tmp_path: Path) -> None:
    """Measured 2026-11-27: a run spent its whole 60-step budget before verifying or committing."""
    notes = _budget_notes(_run_reads(tmp_path, 8))
    assert sorted(notes) == [6, 7], notes
    assert "2 steps left of 8" in notes[6] and "commit" in notes[6]
    assert "1 step left of 8" in notes[7] and "Wrap up" in notes[7]


def test_no_budget_note_appears_before_75_percent(tmp_path: Path) -> None:
    notes = _budget_notes(_run_reads(tmp_path, 12))
    assert min(notes) == 9, notes  # ceil(0.75 * 12)
    assert sorted(notes) == [9, 11]


# ---------------------------------------------------------------------------
# Task 13: declined network request tells the model how to retry
# ---------------------------------------------------------------------------


def test_shell_run_with_network_skipped_contains_retry_guidance(tmp_path: Path) -> None:
    """A shell_run call with network:true that is skipped must tell the model
    how to retry (mention 'network false' and 'if the command does not need the network')."""
    replies = [
        ModelReply(
            tool_calls=[
                {
                    "name": "shell_run",
                    "arguments": {"argv": ["echo", "hello"], "network": True},
                }
            ]
        ),
        ModelReply(text="done after retry guidance"),
    ]
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies)
    started = runtime.start(RunRequest("network skip test", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    # Skip the approval (decline)
    runtime.approve(started["run_id"], waiting["approvals"][0]["id"], "skip")
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert payload["run"]["status"] == "succeeded"
    # The tool result should contain the network-specific guidance
    tool_content = fake.calls[1]["messages"][-1]["content"]
    assert "declined" in tool_content, f"expected 'declined' in: {tool_content}"
    assert "network false" in tool_content.lower(), (
        f"expected 'network false' in: {tool_content}"
    )
    assert "if the command does not need the network" in tool_content.lower(), (
        f"expected 'if the command does not need the network' in: {tool_content}"
    )


def test_shell_run_without_network_skipped_keeps_existing_wording(tmp_path: Path) -> None:
    """A shell_run call WITHOUT network:true that is skipped keeps the original
    declined message exactly."""
    replies = [
        ModelReply(
            tool_calls=[
                {
                    "name": "shell_run",
                    "arguments": {"argv": ["echo", "hello"]},  # no network key
                }
            ]
        ),
        ModelReply(text="done"),
    ]
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies)
    started = runtime.start(RunRequest("no-network skip test", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    runtime.approve(started["run_id"], waiting["approvals"][0]["id"], "skip")
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert payload["run"]["status"] == "succeeded"
    tool_content = fake.calls[1]["messages"][-1]["content"]
    # Must NOT contain the new network-specific guidance
    assert "if the command does not need the network" not in tool_content, (
        f"unexpected network guidance in: {tool_content}"
    )
    # Original wording must still be present
    assert "Do not retry it; continue without it" in tool_content, (
        f"expected original wording in: {tool_content}"
    )


def test_fs_write_skipped_keeps_existing_wording(tmp_path: Path) -> None:
    """A skipped fs_write must keep the existing declined message exactly."""
    replies = [
        ModelReply(
            tool_calls=[
                {"name": "fs_write", "arguments": {"path": "x.txt", "content": "hi"}},
            ]
        ),
        ModelReply(text="done"),
    ]
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies)
    started = runtime.start(RunRequest("fs_write skip test", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    runtime.approve(started["run_id"], waiting["approvals"][0]["id"], "skip")
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert payload["run"]["status"] == "succeeded"
    tool_content = fake.calls[1]["messages"][-1]["content"]
    assert "if the command does not need the network" not in tool_content, (
        f"unexpected network guidance in: {tool_content}"
    )
    assert "Do not retry it; continue without it" in tool_content, (
        f"expected original wording in: {tool_content}"
    )


def _pending_approval(runtime, run_id):
    """Return the id of the first pending approval for a run."""
    payload = runtime.inspect(run_id)
    pending = [
        a for a in payload.get("approvals", [])
        if a["status"] == "pending"
    ]
    assert len(pending) >= 1, f"no pending approvals: {payload['approvals']}"
    return pending[0]["id"]


def test_shell_run_network_skipped_then_approved_on_retry(tmp_path: Path) -> None:
    """After a shell_run with network:true is skipped, the model retries the
    same argv without network and that retry is approved and runs."""
    replies = [
        # First call: shell_run with network:true (will be skipped)
        ModelReply(
            tool_calls=[
                {
                    "name": "shell_run",
                    "arguments": {"argv": ["echo", "first"], "network": True},
                }
            ]
        ),
        # After seeing the declined message, model retries without network
        ModelReply(
            tool_calls=[
                {
                    "name": "shell_run",
                    "arguments": {"argv": ["echo", "first"]},  # no network
                }
            ]
        ),
        ModelReply(text="done after retry"),
    ]
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies)
    started = runtime.start(RunRequest("network skip then approve", str(workspace)))

    # First approval: skip (decline)
    wait_for(runtime, started["run_id"], {"awaiting_approval"})
    ap1 = _pending_approval(runtime, started["run_id"])
    runtime.approve(started["run_id"], ap1, "skip")

    # Second approval: approve (the retry)
    wait_for(runtime, started["run_id"], {"awaiting_approval"})
    ap2 = _pending_approval(runtime, started["run_id"])
    runtime.approve(started["run_id"], ap2, True)

    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert payload["run"]["status"] == "succeeded"

    # Verify the second shell_run actually ran (output captured in tool result)
    tool_msgs = [
        m["content"] for c in fake.calls for m in c["messages"] if m.get("role") == "tool"
    ]
    # The second shell_run should have produced output, not an error
    last_tool = tool_msgs[-1]
    assert "declined" not in last_tool.lower(), (
        f"expected the retry to succeed, but got: {last_tool}"
    )


# -- a transient model outage must not end a long run -------------------------


class OutageThenReply:
    """Raises ModelUnavailable `outages` times, then answers; counts every call."""

    def __init__(self, outages: int, error: Exception | None = None) -> None:
        self.outages = outages
        self.error = error
        self.calls = 0

    def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
        del should_cancel
        self.calls += 1
        if self.calls <= self.outages:
            from faraday_ops.workbench.model import ModelUnavailable

            raise self.error or ModelUnavailable("the local model is unreachable: timed out")
        if on_delta:
            on_delta("done")
        return ModelReply(text="done")


def _retry_cfg(delays) -> dict:
    return {"workbench": {"runtime": {"model_retry_s": delays}}}


def test_a_transient_model_outage_is_retried_and_the_run_completes(tmp_path: Path) -> None:
    model = OutageThenReply(outages=1)
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [], model=model, cfg=_retry_cfg([0, 0])
    )
    started = runtime.start(RunRequest("say done", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    assert payload["run"]["status"] == "succeeded"
    retries = [e for e in payload["events"] if e["kind"] == "run.model_retry"]
    assert len(retries) == 1 and retries[0]["data"]["attempt"] == 1
    assert model.calls == 2


def test_a_persistent_outage_fails_after_every_attempt_and_says_so(tmp_path: Path) -> None:
    model = OutageThenReply(outages=99)
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [], model=model, cfg=_retry_cfg([0, 0])
    )
    started = runtime.start(RunRequest("say done", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    assert payload["run"]["status"] == "failed"
    assert "after 3 attempts" in payload["run"]["reason"]
    assert model.calls == 3


def test_a_model_error_that_is_not_an_outage_is_not_retried(tmp_path: Path) -> None:
    model = OutageThenReply(outages=99, error=ModelError("bad request"))
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [], model=model, cfg=_retry_cfg([0, 0])
    )
    started = runtime.start(RunRequest("say done", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    assert payload["run"]["status"] == "failed" and model.calls == 1


def test_cancelling_during_the_retry_wait_stops_the_run_promptly(tmp_path: Path) -> None:
    model = OutageThenReply(outages=99)
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [], model=model, cfg=_retry_cfg([60])
    )
    started = runtime.start(RunRequest("say done", str(workspace)))
    deadline = time.monotonic() + 5
    while model.calls < 1 and time.monotonic() < deadline:
        time.sleep(0.02)
    runtime.cancel(started["run_id"])
    payload = wait_for(runtime, started["run_id"], {"cancelled", "failed", "succeeded"}, timeout=5.0)
    assert payload["run"]["status"] == "cancelled"


def test_think_block_tool_json_never_runs_and_is_not_saved(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [ModelReply(text='<think>{"name":"fs_read","arguments":{"path":"secret.txt"}}</think>real answer')],
    )
    (workspace / "secret.txt").write_text("secret", encoding="utf-8")
    started = runtime.start(RunRequest("answer", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    record = session.load_session(started["session_id"])
    assert record["transcript"][-1] == {"role": "assistant", "content": "real answer"}
    assert not any(event["kind"] == "run.tool" for event in payload["events"])


def test_split_think_tag_never_reaches_the_event_bus(tmp_path: Path) -> None:
    class SplitThinkModel:
        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            del should_cancel
            if on_delta is not None:
                on_delta("real <thi")
                on_delta("nk>hidden")
                on_delta("</thi")
                on_delta("nk> answer")
            return ModelReply(text="real  answer")

    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [], model=SplitThinkModel()
    )
    started = runtime.start(RunRequest("stream", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    deltas = "".join(
        event["data"]["text"]
        for event in payload["events"]
        if event["kind"] == "run.delta"
    )
    assert "hidden" not in deltas
    assert "real" in deltas


def test_a_long_streamed_chunk_is_published_whole_not_cut_at_4000(tmp_path: Path) -> None:
    long = "x" * 9000

    class Big:
        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            del should_cancel
            if on_delta is not None:
                on_delta(long)
            return ModelReply(text=long)

    runtime, _fake, workspace, _store, _bus = make_runtime(tmp_path, [], model=Big())
    started = runtime.start(RunRequest("stream", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    streamed = "".join(
        str((e.get("data") or {}).get("text") or "") for e in payload["events"] if e["kind"] == "run.delta"
    )
    assert streamed == long


def test_a_finished_answer_that_names_a_file_it_never_wrote_carries_a_warning(
    tmp_path: Path,
) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(text="Done. I have prepared the final report in `NIGHT-REPORT.md`.")]
    )
    started = runtime.start(RunRequest("report", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})

    done = next(event for event in payload["events"] if event["kind"] == "run.done")
    assert "NIGHT-REPORT.md" in done["data"]["text"]
    assert "not in the workspace" in done["data"]["text"]
    record = session.load_session(started["session_id"])
    assert "not in the workspace" in record["transcript"][-1]["content"]


def test_a_how_to_question_is_not_limited_to_the_workspace(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply(text="ok")])
    started = runtime.start(RunRequest("how do I ssh into this computer", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    told = " ".join(str(m["content"]) for m in fake.calls[0]["messages"] if m["role"] == "system")
    assert "how-to or general question is answered from what you know" in told
    assert "never call it blocked" in told and "Only claims about this project" in told


def test_a_build_run_is_told_to_build_not_to_interview_and_a_plan_run_is_not(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(text="ok")], approval_timeout_s=1
    )
    started = runtime.start(RunRequest("build me my own website", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    system = fake.calls[0]["messages"][0]["content"]
    assert "build it now" in system and "YOUR NAME" in system and "fs_read and fs_list" in system
    runtime2, fake2, workspace2, _s, _b = make_runtime(tmp_path / "two", [ModelReply(text="ok")])
    plan = runtime2.start(RunRequest("how would you build a site", str(workspace2), mode="plan"))
    wait_for(runtime2, plan["run_id"], {"succeeded", "failed"})
    assert "build it now" not in fake2.calls[0]["messages"][0]["content"]


def test_a_build_run_that_asks_whether_to_go_ahead_is_told_to_write_the_files(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(text="Here is my plan. Shall I go ahead and build this now?"),
            ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "index.html", "content": "<h1>YOUR NAME</h1>\n"}}]),
            ModelReply(text="Built index.html with placeholders."),
            ModelReply(text="Built index.html with placeholders."),  # again, after being asked once to look at the page
        ],
    )
    started = runtime.start(RunRequest("build me my own website", str(workspace)))
    first = wait_for(runtime, started["run_id"], {"awaiting_approval", "succeeded", "failed"})
    assert first["run"]["status"] == "awaiting_approval"  # it went to write, not to a final answer
    runtime.approve(started["run_id"], first["approvals"][0]["id"], True)
    done = wait_for(runtime, started["run_id"], {"succeeded", "failed"})
    assert done["run"]["status"] == "succeeded"
    assert (workspace / "index.html").exists()
    assert any("Do not ask me to go ahead" in str(m["content"]) for m in fake.calls[1]["messages"])

def _plan_then_build(tmp_path: Path, build_replies: list[ModelReply]):
    plan_text = (
        "I will write made.txt and run one check.\n"
        "```approvals\nwrite: made.txt\nshell: ls\n```"
    )
    runtime, _fake, workspace, _store, bus = make_runtime(
        tmp_path, [ModelReply(text=plan_text), *build_replies]
    )
    (workspace / "made.txt").write_text("before\n", encoding="utf-8")
    plan = runtime.start(RunRequest("plan a change", str(workspace), mode="plan"))
    wait_for(runtime, plan["run_id"], {"succeeded"})
    return runtime, workspace, bus, plan["run_id"]


def test_a_plan_lists_its_approvals_and_the_build_skips_only_those(tmp_path: Path) -> None:
    """Approved plan items go ahead; a file the plan never named still asks."""
    def write(path: str, text: str) -> dict:
        return {"name": "fs_write", "arguments": {"path": path, "content": text}}

    runtime, workspace, _bus, plan_id = _plan_then_build(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "made.txt"}}, write("made.txt", "after\n")]),
            ModelReply(tool_calls=[write("other.txt", "surprise\n")]),
            ModelReply(text="done"),
        ],
    )
    events = wait_for(runtime, plan_id, {"succeeded"})["events"]
    done = [event for event in events if event["kind"] == "run.done"][-1]
    assert done["data"]["planned"] == [
        {"kind": "write", "target": "made.txt"},
        {"kind": "shell", "target": "ls"},
    ]
    started = runtime.start(
        RunRequest.from_body(
            {
                "prompt": "carry out the plan",
                "workspace": str(workspace),
                "approved_plan": {"run_id": plan_id, "items": [{"kind": "write", "target": "made.txt"}]},
            }
        )
    )
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval", "succeeded", "failed"})
    assert waiting["run"]["status"] == "awaiting_approval"
    assert (workspace / "made.txt").read_text(encoding="utf-8") == "after\n"
    statuses = {item["target"]: item["status"] for item in waiting["approvals"]}
    assert statuses == {"made.txt": "approved", "other.txt": "pending"}


def test_a_build_cannot_claim_an_approval_its_plan_never_listed(tmp_path: Path) -> None:
    runtime, workspace, _bus, plan_id = _plan_then_build(tmp_path, [])
    body = {
        "prompt": "carry out the plan",
        "workspace": str(workspace),
        "approved_plan": {"run_id": plan_id, "items": [{"kind": "shell", "target": "rm -rf ."}]},
    }
    with pytest.raises(WorkbenchError) as caught:
        runtime.start(RunRequest.from_body(body))
    assert caught.value.code == "invalid_plan"
    with pytest.raises(WorkbenchError):
        runtime.start(RunRequest.from_body({**body, "approved_plan": {"run_id": "nope", "items": []}}))


def test_plan_approvals_never_cover_the_network_or_other_kinds() -> None:
    from faraday_ops.workbench import planned

    agreed = frozenset({("shell", "npm install"), ("write", "a.txt")})
    assert planned.covers(agreed, "shell", "npm install", network=False, tool="shell_run")
    assert not planned.covers(agreed, "shell", "npm install", network=True, tool="shell_run")
    assert not planned.covers(agreed, "shell", "npm install --force", network=False, tool="shell_run")
    assert not planned.covers(frozenset({("network", "https://x")}), "network", "https://x", network=False, tool="shell_run")
    assert not planned.covers(frozenset({("screen", "w")}), "screen", "w", network=False, tool="shell_run")


def test_a_planned_shell_command_covers_only_the_shell_tools() -> None:
    from faraday_ops.workbench import planned

    agreed = frozenset({('shell', 'ls'), ('write', 'made.txt')})
    assert planned.covers(agreed, 'shell', 'ls', network=False, tool='shell_run')
    assert planned.covers(agreed, 'shell', 'ls', network=False, tool='test_run')
    assert not planned.covers(agreed, 'shell', 'ls', network=False, tool='site_create')
    for tool in ('fs_write', 'fs_patch', 'fs_edit', 'fs_multi_edit'):
        assert planned.covers(agreed, 'write', 'made.txt', network=False, tool=tool)
    for tool in ('git_commit', 'site_create', 'commitment_add', 'delegate'):
        assert not planned.covers(agreed, 'write', 'made.txt', network=False, tool=tool)


def test_a_plan_approval_for_a_file_does_not_cover_a_git_commit_of_it(tmp_path: Path) -> None:
    runtime, workspace, _bus, plan_id = _plan_then_build(
        tmp_path,
        [
            ModelReply(tool_calls=[{'name': 'git_commit', 'arguments': {'message': 'm', 'paths': ['made.txt']}}]),
            ModelReply(text='done'),
        ],
    )
    started = runtime.start(
        RunRequest.from_body(
            {
                'prompt': 'carry out the plan',
                'workspace': str(workspace),
                'approved_plan': {'run_id': plan_id, 'items': [{'kind': 'write', 'target': 'made.txt'}]},
            }
        )
    )
    waiting = wait_for(runtime, started['run_id'], {'awaiting_approval', 'succeeded', 'failed'})
    assert waiting['run']['status'] == 'awaiting_approval'
    assert any(a['target'] == 'made.txt' and a['status'] == 'pending' for a in waiting['approvals'])

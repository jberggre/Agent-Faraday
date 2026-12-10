"""A run writes its session where it started, not where the test ends up.

The defect: 770 of the owner's real ~/.faraday/sessions were written by test
runs. Each has a cwd under /tmp/pytest-of-james. The cause is that the run's
background thread saves the session after the test has ended and the variable
has been restored, so paths.sessions_dir() falls back to the real home.

The fix: when a run starts, the runtime resolves paths.sessions_dir() once and
keeps it on the run. Every later session save or load for that run uses the kept
folder, so a late write lands where the run began.
"""
from __future__ import annotations

import time
from pathlib import Path

from faraday_ops import budget
from faraday_ops.workbench.model import FakeModel, ModelError, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.events import EventBus


def make_runtime(tmp_path: Path, responses, *, model=None, **kwargs):
    """Copy of make_runtime from tests/test_workbench_runtime.py."""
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


def wait_for_run(runtime: AgentRuntime, run_id: str, timeout: float = 5.0) -> dict:
    """Wait for a run to finish, returning its final state."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = runtime.inspect(run_id)
        if payload["run"]["status"] in {"succeeded", "failed", "cancelled"}:
            return payload
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} did not finish in time")


def test_a_run_writes_its_session_where_it_started(tmp_path: Path, monkeypatch) -> None:
    """A run that starts under home A writes its session under A, even if the test
    changes FARADAY_HOME to B before the run finishes."""
    home_a = tmp_path / "a"
    home_b = tmp_path / "b"
    monkeypatch.setenv("FARADAY_HOME", str(home_a))

    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [ModelReply(text="finished")],
    )

    started = runtime.start(RunRequest("do something", str(workspace)))
    run_id = started["run_id"]

    # Change the home before the run finishes. The background thread may still be
    # writing the session when this happens.
    monkeypatch.setenv("FARADAY_HOME", str(home_b))

    wait_for_run(runtime, run_id)

    # The session file must be under home_a/sessions, not home_b/sessions.
    sessions_a = home_a / "sessions"
    sessions_b = home_b / "sessions"
    assert sessions_a.is_dir(), f"home_a/sessions was not created: {sessions_a}"
    files_a = list(sessions_a.glob("fs-*.json"))
    assert files_a, f"no session files under home_a/sessions: {sessions_a}"
    # home_b should have no sessions directory, or an empty one.
    if sessions_b.is_dir():
        files_b = list(sessions_b.glob("fs-*.json"))
        assert not files_b, f"session files leaked to home_b/sessions: {files_b}"


def test_a_failed_start_still_writes_under_the_start_home(tmp_path: Path, monkeypatch) -> None:
    """A run whose model raises ModelError on its first reply still writes its
    session under the home it started with, not the home the test ends with."""

    class FailingModel:
        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            raise ModelError("the model failed on purpose")

    home_a = tmp_path / "a"
    home_b = tmp_path / "b"
    monkeypatch.setenv("FARADAY_HOME", str(home_a))

    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [],
        model=FailingModel(),
    )

    started = runtime.start(RunRequest("do something", str(workspace)))
    run_id = started["run_id"]

    # Change the home before the run finishes.
    monkeypatch.setenv("FARADAY_HOME", str(home_b))

    wait_for_run(runtime, run_id)

    # The session file must be under home_a/sessions, not home_b/sessions.
    sessions_a = home_a / "sessions"
    sessions_b = home_b / "sessions"
    assert sessions_a.is_dir(), f"home_a/sessions was not created: {sessions_a}"
    files_a = list(sessions_a.glob("fs-*.json"))
    assert files_a, f"no session files under home_a/sessions: {sessions_a}"
    # home_b should have no sessions directory, or an empty one.
    if sessions_b.is_dir():
        files_b = list(sessions_b.glob("fs-*.json"))
        assert not files_b, f"session files leaked to home_b/sessions: {files_b}"

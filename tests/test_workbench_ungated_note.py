"""A computer with no temperature reading says so on the run, instead of implying protection."""
from __future__ import annotations

import time

from faraday_ops import budget
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime
from faraday_ops.workbench.store import WorkbenchStore


def _started(tmp_path, measured):
    store = WorkbenchStore(tmp_path / "workbench.db")
    runtime = AgentRuntime(
        {"daemon": {"gpu_minutes_per_day": 100}, "workbench": {"workspaces": {"roots": [str(tmp_path)]}, "runtime": {"sandbox": "off"}}},
        store=store,
        bus=EventBus(store),
        model_factory=lambda _c, _a: FakeModel([ModelReply(text="ok")]),
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40 if measured else None, measured=measured),
        budget_path=tmp_path / "daemon_budget.json",
        gpu_sample_s=0.2,
    )
    workspace = tmp_path / "w"
    workspace.mkdir()
    run = runtime.start({"prompt": "x", "workspace": str(workspace)})
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        events = runtime.events(run["run_id"], 0)["events"]
        found = [e for e in events if e["kind"] == "run.started"]
        if found:
            return found[0]["data"]
        time.sleep(0.02)
    raise AssertionError("no run.started")


def test_an_unreadable_card_adds_a_plain_note(tmp_path):
    data = _started(tmp_path, measured=False)
    assert "no temperature reading" in data["gpu_note"]


def test_a_readable_card_adds_none(tmp_path):
    assert _started(tmp_path, measured=True)["gpu_note"] == ""


def test_a_driver_that_is_installed_but_silent_still_refuses(tmp_path):

    store = WorkbenchStore(tmp_path / "workbench.db")
    runtime = AgentRuntime(
        {"daemon": {"gpu_minutes_per_day": 100}, "workbench": {"workspaces": {"roots": [str(tmp_path)]}}},
        store=store,
        bus=EventBus(store),
        model_factory=lambda _c, _a: FakeModel([ModelReply(text="ok")]),
        gpu_sampler=lambda: budget.GpuSample(measured=False, driver_present=True, detail="query failed"),
        budget_path=tmp_path / "daemon_budget.json",
        gpu_sample_s=0.2,
    )
    workspace = tmp_path / "w"
    workspace.mkdir()
    run = runtime.start({"prompt": "x", "workspace": str(workspace)})
    assert run["run"]["status"] == "failed"
    assert "unmeasured" in run["run"]["reason"]

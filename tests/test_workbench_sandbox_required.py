"""A write-capable run on Linux refuses to start without a sandbox."""
from __future__ import annotations

import pytest

from faraday_ops import budget
from faraday_ops.workbench import runtime_controls as runtime_mod
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime
from faraday_ops.workbench.store import WorkbenchStore


def _runtime(tmp_path, sandbox="workspace-write"):
    import os

    os.environ.pop("FARADAY_ALLOW_NO_SANDBOX", None)
    store = WorkbenchStore(tmp_path / "workbench.db")
    return AgentRuntime(
        {
            "daemon": {"gpu_minutes_per_day": 100},
            "workbench": {"workspaces": {"roots": [str(tmp_path)]}, "runtime": {"sandbox": sandbox}},
        },
        store=store,
        bus=EventBus(store),
        model_factory=lambda _c, _a: FakeModel([ModelReply(text="ok")]),
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "daemon_budget.json",
        gpu_sample_s=0.2,
    )


def _ws(tmp_path):
    path = tmp_path / "w"
    path.mkdir()
    return str(path)


def test_build_refuses_without_bwrap_on_linux(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_mod.sandbox_mod, "available", lambda: False)
    monkeypatch.setattr(runtime_mod.sys, "platform", "linux")
    with pytest.raises(WorkbenchError) as caught:
        _runtime(tmp_path).start({"prompt": "x", "workspace": _ws(tmp_path), "mode": "build"})
    assert caught.value.code == "sandbox_unavailable"
    assert "bubblewrap" in caught.value.message


def test_plan_mode_and_an_explicit_off_still_start(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_mod.sandbox_mod, "available", lambda: False)
    monkeypatch.setattr(runtime_mod.sys, "platform", "linux")
    assert _runtime(tmp_path).start({"prompt": "x", "workspace": _ws(tmp_path), "mode": "plan"})["ok"]
    other = tmp_path / "o"
    other.mkdir()
    off = _runtime(other, sandbox="off")
    assert off.start({"prompt": "x", "workspace": _ws(other), "mode": "build"})["ok"]


def test_other_platforms_keep_the_warning(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_mod.sandbox_mod, "available", lambda: False)
    monkeypatch.setattr(runtime_mod.sys, "platform", "darwin")
    assert _runtime(tmp_path).start({"prompt": "x", "workspace": _ws(tmp_path), "mode": "build"})["ok"]

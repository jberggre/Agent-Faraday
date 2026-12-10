"""Two starts at once must not both take the GPU lease."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import budget
from faraday_ops.workbench import runtime as runtime_mod
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime
from faraday_ops.workbench.store import WorkbenchStore


def _runtime(tmp_path: Path) -> AgentRuntime:
    store = WorkbenchStore(tmp_path / "workbench.db")
    fake = FakeModel([ModelReply(text="done")])
    return AgentRuntime(
        {
            "daemon": {"gpu_minutes_per_day": 100, "gpu_sample_s": 0.02},
            "workbench": {"workspaces": {"roots": [str(tmp_path)]}},
        },
        store=store,
        bus=EventBus(store),
        model_factory=lambda _cfg, _agent: fake,
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "daemon_budget.json",
        gpu_sample_s=0.2,
    )


def test_a_second_start_during_the_first_is_refused_not_given_the_lease(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    real_acquire = runtime_mod.sprint_mod.acquire
    inner: list[object] = []
    taken: list[str] = []
    racing: list[bool] = []

    def acquire_then_race(*args, **kwargs):
        if not racing:
            racing.append(True)
            # The first start is between its budget check and its lease. A second
            # start arrives now, before the first has recorded its token.
            try:
                runtime.start({"prompt": "second", "workspace": str(second)})
                inner.append("started")
            except WorkbenchError as exc:
                inner.append(exc.code)
        result = real_acquire(*args, **kwargs)
        taken.append(str(result.get("token")))
        return result

    monkeypatch.setattr(runtime_mod.sprint_mod, "acquire", acquire_then_race)
    started = runtime.start({"prompt": "first", "workspace": str(first)})

    assert started["ok"] is True
    assert inner == ["gpu_busy"]
    assert len(taken) == 1  # the second start never reached the lease file


def test_a_failed_start_frees_the_reservation(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    workspace = tmp_path / "a"
    workspace.mkdir()

    def boom(*args, **kwargs):
        raise OSError("disk full")

    # Patch only acquire: monkeypatch.undo() would also undo conftest's FARADAY_HOME,
    # and the second start below would write its session into the real home.
    with monkeypatch.context() as patched:
        patched.setattr(runtime_mod.sprint_mod, "acquire", boom)
        with pytest.raises(WorkbenchError):
            runtime.start({"prompt": "x", "workspace": str(workspace)})
    assert not runtime._gpu_token
    assert runtime.start({"prompt": "again", "workspace": str(workspace)})["ok"] is True

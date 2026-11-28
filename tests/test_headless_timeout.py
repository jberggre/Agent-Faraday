from __future__ import annotations

import io
import json
import threading
import time
from pathlib import Path

from faraday_ops import budget, headless
from faraday_ops.workbench.model import FakeModel, ModelCancelled, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime


class BlockingModel:
    def __init__(self) -> None:
        self.entered = threading.Event()

    def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
        del on_delta
        self.entered.set()
        while should_cancel is None or not should_cancel():
            time.sleep(0.01)
        raise ModelCancelled("cancelled in the fake model")


def _run(tmp_path: Path, model, *, fmt: str = "text", timeout_s: float = 1.0, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runtimes: list[AgentRuntime] = []
    real_runtime = AgentRuntime

    class CapturingRuntime(real_runtime):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            runtimes.append(self)

    monkeypatch.setattr(headless, "AgentRuntime", CapturingRuntime)
    out = io.StringIO()
    code = headless.run_headless(
        {"workbench": {"workspaces": {"roots": [str(tmp_path)]}}},
        "wait for cancellation",
        str(workspace),
        approve="none",
        fmt=fmt,
        timeout_s=timeout_s,
        out=out,
        model_factory=lambda _cfg, _agent: model,
        store_path=tmp_path / "workbench.db",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )
    return code, out.getvalue(), runtimes[0]


def test_timed_out_text_run_is_cancelled_and_releases_runtime_control(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    model = BlockingModel()
    code, _out, runtime = _run(tmp_path, model, monkeypatch=monkeypatch)

    assert model.entered.is_set()
    assert code == 3
    row = runtime.store.connection().execute("SELECT status FROM runs").fetchone()
    assert row["status"] == "cancelled"
    assert runtime._controls == {}
    assert "timed out after 1s" in capsys.readouterr().err


def test_run_finishing_within_timeout_is_unchanged(
    tmp_path: Path, monkeypatch
) -> None:
    code, out, runtime = _run(
        tmp_path, FakeModel([ModelReply(text="done")]), fmt="json", monkeypatch=monkeypatch
    )
    report = json.loads(out)

    assert code == 0
    assert report["status"] == "succeeded"
    assert "timed_out" not in report
    assert runtime.store.run(report["run_id"])["status"] == "succeeded"


def test_json_report_marks_a_timed_out_run(tmp_path: Path, monkeypatch) -> None:
    code, out, runtime = _run(
        tmp_path, BlockingModel(), fmt="json", monkeypatch=monkeypatch
    )
    report = json.loads(out)

    assert code == 3
    assert report["status"] == "cancelled"
    assert report["timed_out"] is True
    assert "timed out after 1s" in report["text"]
    assert runtime.store.run(report["run_id"])["status"] == "cancelled"


def test_a_run_that_finishes_while_the_timeout_is_being_enforced_keeps_its_real_outcome(tmp_path: Path, monkeypatch) -> None:
    """The cancel wait can race with a normal finish: a success must not be reported as a cancellation."""
    real_drive = headless.driver.drive

    def drive_then_succeed(runtime, run_id, **kwargs):
        payload = real_drive(runtime, run_id, **kwargs)
        return {**payload, "timed_out": True}  # the deadline passed, but the run's own status is what it is

    monkeypatch.setattr(headless.driver, "drive", drive_then_succeed)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    out = io.StringIO()
    code = headless.run_headless(
        {"workbench": {"workspaces": {"roots": [str(tmp_path)]}}},
        "say done",
        str(workspace),
        fmt="json",
        timeout_s=30.0,
        out=out,
        model_factory=lambda _c, _a: FakeModel([ModelReply(text="done")]),
        store_path=tmp_path / "wb.db",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )
    report = json.loads(out.getvalue())
    assert report["status"] == "succeeded" and code == 0 and report["ok"] is True


def _captured_runtime_s(tmp_path: Path, monkeypatch, **extra) -> float:
    seen: dict[str, float] = {}
    real = headless.AgentRuntime

    def spy(*args, **kwargs):
        runtime = real(*args, **kwargs)
        seen["runtime_s"] = runtime.runtime_s
        return runtime

    monkeypatch.setattr(headless, "AgentRuntime", spy)
    ws = tmp_path / "ws"
    ws.mkdir()
    headless.run_headless(
        {"workbench": {"workspaces": {"roots": [str(tmp_path)]}}},
        "hi",
        str(ws),
        approve="none",
        fmt="json",
        out=io.StringIO(),
        model_factory=lambda _c, _a: FakeModel([ModelReply(text="done")]),
        store_path=tmp_path / "wb.db",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
        **extra,
    )
    return seen["runtime_s"]


def test_the_timeout_is_also_the_runs_own_runtime_budget(tmp_path: Path, monkeypatch) -> None:
    assert _captured_runtime_s(tmp_path, monkeypatch, timeout_s=7200.0) == 7200.0


def test_an_explicit_runtime_budget_wins_over_the_timeout(tmp_path: Path, monkeypatch) -> None:
    assert _captured_runtime_s(tmp_path, monkeypatch, timeout_s=7200.0, runtime_s=900.0) == 900.0

"""GPU budget extension via approval: mid-run cap reached asks for minutes, not failure."""
from __future__ import annotations

import json
import time
from pathlib import Path


from faraday_ops import budget, headless
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore


def _cfg(tmp_path: Path) -> dict:
    return {
        "daemon": {"gpu_minutes_per_day": 10, "gpu_sample_s": 0.02},
        "workbench": {"workspaces": {"roots": [str(tmp_path)]}},
    }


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
    kwargs.setdefault("gpu_sample_s", 0.2)  # the monitor beats every interval (the default is 15 s); 0.2 s credits ~0.003 min per beat
    runtime = AgentRuntime(
        kwargs.pop("cfg", _cfg(tmp_path)),  # a 10-minute day, so the cap is easy to reach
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


def _set_spent(tmp_path: Path, minutes: float) -> None:
    """Pre-populate the budget file so the monitor sees the cap already reached.

    The value must be strictly less than the daily cap so the start gate passes,
    but close enough that one more sample pushes it over.
    """
    day = budget.local_day(_cfg(tmp_path))
    state = {**budget.empty_state(day), "minutes": minutes}
    budget.save_state(_cfg(tmp_path), state, path=tmp_path / "daemon_budget.json")


# ---------------------------------------------------------------------------
# Test 1: reaching the cap puts the run into awaiting_approval with kind "gpu"
# ---------------------------------------------------------------------------

def test_reaching_cap_puts_run_into_awaiting_approval_with_gpu_kind(tmp_path: Path) -> None:
    """A run whose sampler reports 90% utilisation and whose tiny cap is reached
    should enter ``awaiting_approval`` with an approval of kind "gpu", NOT fail."""
    # Set spent just below the cap so the start gate passes,
    # but one sample will push it over.
    _set_spent(tmp_path, 9.99)

    class SlowModel:
        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            time.sleep(1.0)
            return ModelReply(text="done")

    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [],
        model=SlowModel(),
        gpu_sampler=lambda: budget.GpuSample(util_pct=90, temp_c=50, measured=True),
        approval_timeout_s=10.0,
    )
    started = runtime.start(RunRequest("test gpu extend", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    approvals = waiting.get("approvals") or []
    assert len(approvals) > 0, f"no approvals: {waiting}"
    approval = approvals[0]
    assert approval.get("kind") == "gpu", f"expected kind 'gpu', got '{approval.get('kind')}'"
    assert approval.get("status") == "pending"


# ---------------------------------------------------------------------------
# Test 2: approving extends the budget and the run succeeds
# ---------------------------------------------------------------------------

def test_approving_extends_budget_and_run_succeeds(tmp_path: Path) -> None:
    """Approving the gpu-kind approval extends the budget file (extra_minutes equals
    the step), the run then finishes succeeded, and a ``run.gpu_extended`` event exists."""
    _set_spent(tmp_path, 9.99)

    class SlowModel:
        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            time.sleep(1.0)
            return ModelReply(text="done")

    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [],
        model=SlowModel(),
        gpu_sampler=lambda: budget.GpuSample(util_pct=90, temp_c=50, measured=True),
        approval_timeout_s=10.0,
    )
    started = runtime.start(RunRequest("test approve extend", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    approvals = waiting.get("approvals") or []
    assert len(approvals) > 0
    approval_id = approvals[0]["id"]

    # Approve the gpu-kind approval
    runtime.approve(started["run_id"], approval_id, True)

    # The run should now succeed
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert payload["run"]["status"] == "succeeded"

    # Check the budget file: extra_minutes should equal the step (60 by default)
    stored = budget.load_state(_cfg(tmp_path), path=runtime._budget_path)
    assert stored.get("extra_minutes", 0) >= 60, f"expected extra_minutes >= 60, got {stored.get('extra_minutes')}"

    # Check for the run.gpu_extended event
    events = payload.get("events") or []
    gpu_extended = [e for e in events if e["kind"] == "run.gpu_extended"]
    assert len(gpu_extended) > 0, f"no run.gpu_extended event found: {[e['kind'] for e in events]}"


# ---------------------------------------------------------------------------
# Test 3: denying ends the run failed with the hint
# ---------------------------------------------------------------------------

def test_denying_ends_run_failed_with_hint(tmp_path: Path) -> None:
    """Denying the gpu-kind approval ends the run failed and the reason contains
    ``faraday gpu extend``."""
    _set_spent(tmp_path, 9.99)

    class SlowModel:
        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            time.sleep(1.0)
            return ModelReply(text="done")

    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [],
        model=SlowModel(),
        gpu_sampler=lambda: budget.GpuSample(util_pct=90, temp_c=50, measured=True),
        approval_timeout_s=10.0,
    )
    started = runtime.start(RunRequest("test deny extend", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    approvals = waiting.get("approvals") or []
    assert len(approvals) > 0
    approval_id = approvals[0]["id"]

    # Deny the gpu-kind approval
    runtime.approve(started["run_id"], approval_id, False)

    payload = wait_for(runtime, started["run_id"], {"failed"})
    assert payload["run"]["status"] == "failed"
    reason = payload["run"].get("reason", "")
    assert "faraday gpu extend" in reason.lower(), f"expected 'faraday gpu extend' in reason: {reason}"


# ---------------------------------------------------------------------------
# Test 4: pending approval is not cancelled by the budget condition
# ---------------------------------------------------------------------------

def test_pending_approval_not_cancelled_by_budget(tmp_path: Path) -> None:
    """The approval being pending does not get cancelled by the budget condition
    (no ``cancelled`` approval status)."""
    _set_spent(tmp_path, 9.99)

    class SlowModel:
        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            time.sleep(1.0)
            return ModelReply(text="done")

    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [],
        model=SlowModel(),
        gpu_sampler=lambda: budget.GpuSample(util_pct=90, temp_c=50, measured=True),
        approval_timeout_s=10.0,
    )
    started = runtime.start(RunRequest("test no cancel", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    approvals = waiting.get("approvals") or []
    assert len(approvals) > 0

    # The approval should still be pending (not cancelled)
    approval = approvals[0]
    assert approval.get("status") == "pending", f"approval status was '{approval.get('status')}', expected 'pending'"


# ---------------------------------------------------------------------------
# Test 5: --approve sandboxed does NOT grant gpu-kind approvals
# ---------------------------------------------------------------------------

def test_sandboxed_does_not_grant_gpu_approval(tmp_path: Path) -> None:
    """With ``--approve sandboxed`` a gpu-kind approval is not auto-granted;
    the run fails with the hint."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("x = 1\n")

    # Pre-populate budget so the monitor will trigger during the run.
    day = budget.local_day(_cfg(tmp_path))
    state = {**budget.empty_state(day), "minutes": 9.99}
    budget.save_state(_cfg(tmp_path), state, path=tmp_path / "budget.json")

    class SlowModel:  # long enough for the monitor to notice the cap before the run would finish
        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            time.sleep(1.0)
            return ModelReply(text="done")

    model = SlowModel()

    out = __import__("io").StringIO()
    code = headless.run_headless(
        _cfg(tmp_path),
        "test sandboxed gpu",
        str(ws),
        approve="sandboxed",
        fmt="json",
        timeout_s=8.0,
        out=out,
        model_factory=lambda _c, _a: model,
        store_path=tmp_path / "wb.db",
        gpu_sampler=lambda: budget.GpuSample(util_pct=90, temp_c=50, measured=True),
        budget_path=tmp_path / "budget.json",
        gpu_sample_s=0.2,
    )

    # The run should fail because the gpu approval is not granted
    assert code != 0, f"expected non-zero exit, got {code}"
    report = json.loads(out.getvalue())
    assert report["status"] == "failed", f"expected failed, got {report['status']}"
    # The hint should be in the text
    text = str(report.get("text", ""))
    assert "faraday gpu extend" in text.lower(), f"expected 'faraday gpu extend' in text: {text}"


# ---------------------------------------------------------------------------
# Test 6: monitor uses the new cap after extension
# ---------------------------------------------------------------------------

def test_monitor_uses_new_cap_after_extension(tmp_path: Path) -> None:
    """After an extension, the monitor compares against the new cap. A run that
    keeps going does not immediately ask again while minutes < the new cap."""
    _set_spent(tmp_path, 9.99)

    class SlowModel:
        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            time.sleep(1.0)
            return ModelReply(text="done")

    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [],
        model=SlowModel(),
        gpu_sampler=lambda: budget.GpuSample(util_pct=90, temp_c=50, measured=True),
        approval_timeout_s=10.0,
    )
    started = runtime.start(RunRequest("test new cap", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    approvals = waiting.get("approvals") or []
    assert len(approvals) > 0
    approval_id = approvals[0]["id"]

    # Approve the gpu-kind approval (extends by 60 minutes)
    runtime.approve(started["run_id"], approval_id, True)

    # The run should succeed without asking again
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert payload["run"]["status"] == "succeeded"


# ---------------------------------------------------------------------------
# Test 7: normal run below cap is unchanged
# ---------------------------------------------------------------------------

def test_normal_run_below_cap_unchanged(tmp_path: Path) -> None:
    """An ordinary run far below the cap is unchanged: no approval of kind 'gpu' appears."""
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [ModelReply(text="done")],
    )
    started = runtime.start(RunRequest("normal run", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    assert payload["run"]["status"] == "succeeded"
    # No gpu-kind approval should appear
    events = payload.get("events") or []
    gpu_approvals = [e for e in events if e.get("kind") == "gpu"]
    assert len(gpu_approvals) == 0, f"unexpected gpu approvals: {gpu_approvals}"


# ---------------------------------------------------------------------------
# After an extension the monitor watches for the NEW cap, and asks again at it
# ---------------------------------------------------------------------------

def test_reaching_the_extended_cap_asks_again(tmp_path: Path) -> None:
    cfg = {**_cfg(tmp_path), "daemon": {"gpu_minutes_per_day": 10, "gpu_extend_step_minutes": 0.05}}
    _set_spent(tmp_path, 9.99)

    class TwoSlowCalls:
        calls = 0

        def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            TwoSlowCalls.calls += 1
            if TwoSlowCalls.calls == 1:
                time.sleep(1.0)
                return ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "note.txt"}}])
            time.sleep(4.5)  # long enough to spend the extra 0.05 minute
            return ModelReply(text="done")

    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [],
        model=TwoSlowCalls(),
        cfg=cfg,
        gpu_sampler=lambda: budget.GpuSample(util_pct=90, temp_c=50, measured=True),
        approval_timeout_s=30.0,
    )
    (workspace / "note.txt").write_text("hello\n", encoding="utf-8")
    started = runtime.start(RunRequest("two calls", str(workspace)))

    first = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    runtime.approve(started["run_id"], first["approvals"][0]["id"], True)
    # The run carries on, spends the extension and must ask a second time.
    deadline = time.monotonic() + 10
    second_id = ""
    while time.monotonic() < deadline and not second_id:
        payload = runtime.inspect(started["run_id"])
        pending = [a for a in payload.get("approvals") or [] if a.get("status") == "pending" and a.get("kind") == "gpu"]
        second_id = pending[0]["id"] if pending else ""
        time.sleep(0.05)
    assert second_id and second_id != first["approvals"][0]["id"], "the extended cap was never enforced"
    runtime.approve(started["run_id"], second_id, True)
    done = wait_for(runtime, started["run_id"], {"succeeded"}, timeout=15.0)
    assert len([e for e in done["events"] if e["kind"] == "run.gpu_extended"]) == 2

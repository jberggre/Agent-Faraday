"""A run the owner started goes first on the GPU; a background run pauses between model calls and goes on after."""
from __future__ import annotations

import os
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from faraday_ops import budget, paths, sprint
from faraday_ops.workbench import driver
from faraday_ops.workbench import runtime as runtime_mod
from faraday_ops.workbench.model import ModelCancelled, ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime


@pytest.fixture
def lease(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    return tmp_path / "home" / "gpu.lease"


def background(tmp_path, replies, **kw):
    runtime, fake, workspace, store, _bus = make_runtime(tmp_path, replies, **kw)
    return runtime, fake, workspace, store


def owner_holds(lease, pid=None, ttl_s=600.0):
    """Another process's owner run, as its start leaves the lease."""
    return sprint.acquire(lease, sprint.INTERACTIVE, pid=pid or os.getpid(), ttl_s=ttl_s, interactive=True, front=True)


def wait_until(check, seconds=8.0):
    stop = time.monotonic() + seconds
    while time.monotonic() < stop:
        if check():
            return True
        time.sleep(0.02)
    return False


def kinds(runtime, run_id):
    return [e["kind"] for e in runtime.inspect(run_id)["events"]]


# --- the lease ------------------------------------------------------------------------------

def test_only_a_live_marked_lease_of_somebody_else_is_first(lease):
    assert not sprint.front_held(lease)
    plain = sprint.acquire(lease, sprint.INTERACTIVE, interactive=True)
    assert not sprint.front_held(lease)
    sprint.release(lease, sprint.INTERACTIVE, token=plain["token"])
    held = owner_holds(lease)
    assert sprint.front_held(lease) and not sprint.front_held(lease, held["token"])
    sprint.release(lease, sprint.INTERACTIVE, token=held["token"])
    assert not sprint.front_held(lease)


def test_an_expired_lease_or_one_whose_process_is_gone_is_not_first(lease):
    owner_holds(lease, ttl_s=-1)
    assert not sprint.front_held(lease)
    owner_holds(lease, pid=2**22 - 3)
    assert not sprint.front_held(lease)


@pytest.mark.parametrize("text", ["", "[]", "{", '{"front": true}', '{"front": true, "expires": "x", "pid": "y"}'])
def test_a_damaged_lease_makes_nobody_wait(lease, text):
    lease.parent.mkdir(parents=True, exist_ok=True)
    lease.write_text(text)
    assert not sprint.front_held(lease)


def test_a_background_start_never_takes_an_owners_lease(lease):
    held = owner_holds(lease)
    refused = sprint.acquire(lease, sprint.INTERACTIVE, interactive=True, after_front=True)
    assert not refused["ok"]
    assert sprint.read_lease(lease)["token"] == held["token"]


def test_an_owners_start_and_the_desktop_still_take_it_at_once(lease):
    owner_holds(lease)
    assert sprint.acquire(lease, sprint.INTERACTIVE, interactive=True, front=True)["ok"]
    assert sprint.acquire(lease, "drive", interactive=True)["ok"]


# --- a run ----------------------------------------------------------------------------------

def test_a_background_run_waits_for_the_owner_and_then_finishes(tmp_path, lease):
    runtime, fake, workspace, _s = background(tmp_path, [ModelReply(text="done")])
    held = owner_holds(lease)
    started = runtime.start(RunRequest("go", str(workspace)))
    assert wait_until(lambda: "run.paused" in kinds(runtime, started["run_id"]))
    time.sleep(0.5)
    assert fake.calls == [] and sprint.read_lease(lease)["token"] == held["token"]
    sprint.release(lease, sprint.INTERACTIVE, token=held["token"])
    final = driver.drive(runtime, started["run_id"], timeout_s=20)
    assert final["run"]["status"] == "succeeded" and "run.resumed" in kinds(runtime, started["run_id"])
    assert wait_until(lambda: not lease.exists()) and runtime._gpu_token is None


def test_it_pauses_between_calls_not_during_one(tmp_path, lease):
    entered, leave = threading.Event(), threading.Event()

    class Model:
        model = "fake"
        calls = 0

        def chat(self, *_a, **_k):
            Model.calls += 1
            if Model.calls == 1:
                entered.set()
                assert leave.wait(10)
                return ModelReply(tool_calls=[{"name": "fs_list", "arguments": {}}])
            return ModelReply(text="done")

    runtime, _f, workspace, _s = background(tmp_path, [], model=Model())
    started = runtime.start(RunRequest("go", str(workspace)))
    assert entered.wait(5)
    held = owner_holds(lease)
    leave.set()
    assert wait_until(lambda: "run.paused" in kinds(runtime, started["run_id"]))
    assert Model.calls == 1 and "run.tool" in kinds(runtime, started["run_id"])
    sprint.release(lease, sprint.INTERACTIVE, token=held["token"])
    assert driver.drive(runtime, started["run_id"], timeout_s=20)["run"]["status"] == "succeeded"


def test_an_owners_run_never_waits(tmp_path, lease):
    runtime, _f, workspace, _s = background(tmp_path, [ModelReply(text="done")])
    owner_holds(lease)
    started = runtime.start(RunRequest("go", str(workspace)), own_tree=True)
    assert driver.drive(runtime, started["run_id"], timeout_s=20)["run"]["status"] == "succeeded"
    assert "run.paused" not in kinds(runtime, started["run_id"])


def test_an_owners_run_marks_the_lease(tmp_path, lease):
    entered, leave = threading.Event(), threading.Event()

    class Model:
        model = "fake"

        def chat(self, *_a, **_k):
            entered.set()
            assert leave.wait(10)
            return ModelReply(text="done")

    runtime, _f, workspace, _s = background(tmp_path, [], model=Model())
    started = runtime.start(RunRequest("go", str(workspace)), own_tree=True)
    assert entered.wait(5) and sprint.front_held(lease)
    leave.set()
    driver.drive(runtime, started["run_id"], timeout_s=20)
    assert wait_until(lambda: not sprint.front_held(lease))


def test_the_time_it_waits_is_not_taken_from_its_own(tmp_path, lease):
    runtime, _f, workspace, _s = background(tmp_path, [ModelReply(text="done")], runtime_s=1.0)
    held = owner_holds(lease)
    started = runtime.start(RunRequest("go", str(workspace)))
    threading.Timer(2.0, lambda: sprint.release(lease, sprint.INTERACTIVE, token=held["token"])).start()
    assert driver.drive(runtime, started["run_id"], timeout_s=1.5)["run"]["status"] == "succeeded"


def test_it_does_not_wait_for_ever(tmp_path, lease, monkeypatch):
    monkeypatch.setattr(runtime_mod, "MAX_PAUSE_S", 0.6)
    runtime, _f, workspace, _s = background(
        tmp_path, [ModelReply(tool_calls=[{"name": "fs_list", "arguments": {}}]), ModelReply(text="done")])
    owner_holds(lease)
    started = runtime.start(RunRequest("go", str(workspace)))
    assert driver.drive(runtime, started["run_id"], timeout_s=20)["run"]["status"] == "succeeded"
    assert kinds(runtime, started["run_id"]).count("run.paused") == 1


def test_it_can_be_cancelled_while_it_waits(tmp_path, lease):
    runtime, _f, workspace, _s = background(tmp_path, [ModelReply(text="done")])
    owner_holds(lease)
    started = runtime.start(RunRequest("go", str(workspace)))
    assert wait_until(lambda: "run.paused" in kinds(runtime, started["run_id"]))
    runtime.cancel(started["run_id"])
    assert wait_until(lambda: runtime.inspect(started["run_id"])["run"]["status"] == "cancelled", 4)
    assert wait_until(lambda: runtime._gpu_token is None)


def test_the_owners_gpu_minutes_are_not_counted_twice(tmp_path, lease):
    counted = []
    runtime, _f, workspace, _s = background(
        tmp_path, [ModelReply(text="done")], gpu_sample_s=0.05,
        gpu_sampler=lambda: counted.append(1) or budget.GpuSample(util_pct=90, temp_c=40, measured=True))
    held = owner_holds(lease)
    started = runtime.start(RunRequest("go", str(workspace)))
    assert wait_until(lambda: "run.paused" in kinds(runtime, started["run_id"]))
    time.sleep(0.2)
    before = len(counted)
    time.sleep(0.5)
    assert len(counted) == before
    sprint.release(lease, sprint.INTERACTIVE, token=held["token"])
    driver.drive(runtime, started["run_id"], timeout_s=20)


def test_a_hosted_run_does_not_wait_for_the_gpu(tmp_path, lease):
    control = type("C", (), {"front": False, "hosted_only": True})()
    owner_holds(lease)
    runtime, _f, _w, _s = background(tmp_path, [])
    began = time.monotonic()
    runtime._wait_for_owner(control)
    assert time.monotonic() - began < 0.2


def test_the_lease_says_when_it_ends_in_utc(lease):
    owner_holds(lease, ttl_s=60)
    when = datetime.fromisoformat(sprint.read_lease(lease)["expires"])
    assert timedelta(seconds=50) < when - datetime.now(UTC) <= timedelta(seconds=60)
    assert isinstance(lease, Path)


class Slow:
    """A model whose call goes on until it is told to stop."""

    model = "fake"

    def __init__(self, replies):
        self.replies, self.calls, self.stopped = list(replies), 0, 0
        self.entered = threading.Event()

    def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
        self.calls += 1
        self.entered.set()
        stop = time.monotonic() + 1.0
        while time.monotonic() < stop:
            if should_cancel():
                self.stopped += 1
                raise ModelCancelled("stopped")
            time.sleep(0.02)
        return self.replies.pop(0)


def test_a_call_under_way_is_given_up_and_asked_again(tmp_path, lease):
    model = Slow([ModelReply(text="done")])
    runtime, _f, workspace, _s = background(tmp_path, [], model=model)
    started = runtime.start(RunRequest("go", str(workspace)))
    assert model.entered.wait(5)
    held = owner_holds(lease)
    assert wait_until(lambda: model.stopped == 1, 2)
    sprint.release(lease, sprint.INTERACTIVE, token=held["token"])
    assert driver.drive(runtime, started["run_id"], timeout_s=20)["run"]["status"] == "succeeded"
    assert model.calls == 2


def test_calls_are_given_up_only_so_often(tmp_path, lease, monkeypatch):
    monkeypatch.setattr(runtime_mod, "MAX_YIELDS", 0)
    model = Slow([ModelReply(text="done")])
    runtime, _f, workspace, _s = background(tmp_path, [], model=model)
    started = runtime.start(RunRequest("go", str(workspace)))
    assert model.entered.wait(5)
    owner_holds(lease)
    assert driver.drive(runtime, started["run_id"], timeout_s=20)["run"]["status"] == "succeeded"
    assert model.stopped == 0


def test_an_owners_own_call_is_stopped_only_by_the_owner(tmp_path, lease):
    model = Slow([ModelReply(text="done")])
    runtime, _f, workspace, _s = background(tmp_path, [], model=model)
    started = runtime.start(RunRequest("go", str(workspace)), own_tree=True)
    assert model.entered.wait(5)
    owner_holds(lease)
    assert driver.drive(runtime, started["run_id"], timeout_s=20)["run"]["status"] == "succeeded"
    assert model.stopped == 0


def test_cancelling_still_cancels_a_background_call(tmp_path, lease):
    model = Slow([ModelReply(text="done")])
    runtime, _f, workspace, _s = background(tmp_path, [], model=model)
    started = runtime.start(RunRequest("go", str(workspace)))
    assert model.entered.wait(5)
    runtime.cancel(started["run_id"])
    assert wait_until(lambda: runtime.inspect(started["run_id"])["run"]["status"] == "cancelled", 4)


# --- found by review ------------------------------------------------------------------------

def test_a_run_that_started_behind_the_owner_takes_the_lease_when_it_is_free(tmp_path, lease, monkeypatch):
    seen = []

    class Model:
        model = "fake"

        def chat(self, *_a, **_k):
            seen.append(bool(sprint.read_lease(lease)))
            return ModelReply(text="done")

    runtime, _f, workspace, _s = background(tmp_path, [], model=Model())
    held = owner_holds(lease)
    real = runtime._wait_for_owner
    # The owner finishes before this run first looks.
    monkeypatch.setattr(runtime, "_wait_for_owner", lambda control: (
        sprint.release(lease, sprint.INTERACTIVE, token=held["token"]), real(control)))
    started = runtime.start(RunRequest("go", str(workspace)))
    driver.drive(runtime, started["run_id"], timeout_s=20)
    assert seen == [True]
    assert wait_until(lambda: not lease.exists()) and runtime._gpu_token is None


class Helped(Slow):
    """The first call asks for a helper; the helper's call is the slow one."""

    def chat(self, messages, tools, *, on_delta=None, should_cancel=None):
        if self.calls == 0:
            self.calls += 1
            return ModelReply(tool_calls=[{"name": "agent_spawn", "arguments": {"prompt": "look"}}])
        return super().chat(messages, tools, should_cancel=should_cancel)


def test_a_helpers_call_gives_way_too(tmp_path, lease):
    model = Helped([ModelReply(text="looked"), ModelReply(text="done")])
    runtime, _f, workspace, _s = background(tmp_path, [], model=model)
    started = runtime.start(RunRequest("go", str(workspace)))
    assert model.entered.wait(5)
    held = owner_holds(lease)
    assert wait_until(lambda: model.stopped == 1, 2)
    sprint.release(lease, sprint.INTERACTIVE, token=held["token"])
    assert driver.drive(runtime, started["run_id"], timeout_s=20)["run"]["status"] == "succeeded"


def test_cancelling_during_a_helpers_call_is_a_cancelled_run(tmp_path, lease):
    model = Helped([ModelReply(text="looked")])
    runtime, _f, workspace, _s = background(tmp_path, [], model=model)
    started = runtime.start(RunRequest("go", str(workspace)))
    assert model.entered.wait(5)
    runtime.cancel(started["run_id"])
    assert wait_until(lambda: runtime.inspect(started["run_id"])["run"]["status"] == "cancelled", 4)

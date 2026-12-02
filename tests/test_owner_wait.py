"""A run the owner started in the App waits for an unanswered approval without failing or holding the GPU.

Unattended runs (no owner on the page) keep the short limit: time passing never approves anything.
"""
from __future__ import annotations

import time

import pytest

from faraday_ops import budget, paths, sprint
from faraday_ops.workbench import runtime as runtime_mod
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime, wait_for

PAGE = "<h1>hello</h1>\n" + ("<p>" + "line of the page " * 20 + "</p>\n") * 40  # well over 12000 characters
WRITE = {"name": "fs_write", "arguments": {"path": "page.html", "content": PAGE}}
ASK = {"name": "ask_owner", "arguments": {"question": "Which colour?", "choices": ["red", "blue"]}}


@pytest.fixture
def lease(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    return tmp_path / "home" / "gpu.lease"


def write_then_done(tmp_path, **kw):
    return make_runtime(
        tmp_path, [ModelReply(tool_calls=[dict(WRITE)]), ModelReply(text="done")], **kw
    )


def pending(runtime, run_id):
    payload = wait_for(runtime, run_id, {"awaiting_approval"})
    return next(a for a in payload["approvals"] if a["status"] == "pending")


def wait_until(check, seconds=8.0):
    stop = time.monotonic() + seconds
    while time.monotonic() < stop:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_an_owner_run_outlasts_the_short_limit_and_writes_when_answered(tmp_path, lease):
    runtime, _f, workspace, _s, _b = write_then_done(tmp_path, approval_timeout_s=0.2, owner_wait_s=30)
    run_id = runtime.start(RunRequest("page", str(workspace)), own_tree=True)["run_id"]
    first = pending(runtime, run_id)
    time.sleep(0.8)  # four times the short limit
    status = runtime.inspect(run_id)
    assert status["run"]["status"] == "awaiting_approval"
    assert status["approvals"][-1]["status"] == "pending"
    assert not (workspace / "page.html").exists()  # never approved by time passing
    runtime.approve(run_id, first["id"], True)
    assert wait_for(runtime, run_id, {"succeeded", "failed"})["run"]["status"] == "succeeded"
    assert (workspace / "page.html").read_text(encoding="utf-8") == PAGE


def test_the_approval_says_it_is_waiting_and_for_how_long(tmp_path, lease):
    runtime, _f, workspace, _s, _b = write_then_done(tmp_path, approval_timeout_s=0.2, owner_wait_s=7200)
    run_id = runtime.start(RunRequest("page", str(workspace)), own_tree=True)["run_id"]
    first = pending(runtime, run_id)
    assert wait_until(lambda: any(e["kind"] == "run.approval" for e in runtime.inspect(run_id)["events"]))
    event = next(e["data"] for e in runtime.inspect(run_id)["events"] if e["kind"] == "run.approval")
    assert event["waiting"] is True and "2 hours" in event["waiting_note"]
    assert first["waiting"] is True and "2 hours" in first["waiting_note"]
    expires = time.mktime(time.strptime(first["expires_at"][:19], "%Y-%m-%dT%H:%M:%S"))
    assert expires - time.time() > 3000
    runtime.cancel(run_id)


def test_the_gpu_is_given_back_while_it_waits_and_taken_again_after(tmp_path, lease):
    counted: list[int] = []
    runtime, _f, workspace, _s, _b = write_then_done(
        tmp_path, approval_timeout_s=0.2, owner_wait_s=30, gpu_sample_s=0.05,
        gpu_sampler=lambda: counted.append(1) or budget.GpuSample(util_pct=90, temp_c=40, measured=True),
    )
    run_id = runtime.start(RunRequest("page", str(workspace)), own_tree=True)["run_id"]
    first = pending(runtime, run_id)
    assert sprint.read_lease(lease) is None and runtime._gpu_token is None
    time.sleep(0.2)
    before = len(counted)
    time.sleep(0.5)
    assert len(counted) == before  # its waiting minutes are not counted against the day
    # Somebody else may use the card meanwhile.
    other = sprint.acquire(lease, "sprint", ttl_s=60)
    assert other["ok"]
    sprint.release(lease, "sprint", token=other["token"])
    runtime.approve(run_id, first["id"], True)
    assert wait_until(lambda: (sprint.read_lease(lease) or {}).get("front") is True or
                      runtime.inspect(run_id)["run"]["status"] == "succeeded")
    assert wait_for(runtime, run_id, {"succeeded"})["run"]["status"] == "succeeded"
    assert wait_until(lambda: sprint.read_lease(lease) is None)
    resumed = [e["data"] for e in runtime.inspect(run_id)["events"] if e["kind"] == "run.resumed"]
    assert resumed and resumed[0]["waited_s"] >= 0.7


def test_it_waits_for_another_owner_run_before_taking_the_gpu_back(tmp_path, lease):
    runtime, _f, workspace, _s, _b = write_then_done(tmp_path, owner_wait_s=30)
    run_id = runtime.start(RunRequest("page", str(workspace)), own_tree=True)["run_id"]
    first = pending(runtime, run_id)
    held = sprint.acquire(lease, sprint.INTERACTIVE, interactive=True, front=True, ttl_s=600)
    runtime.approve(run_id, first["id"], True)
    time.sleep(0.6)
    assert (sprint.read_lease(lease) or {}).get("token") == held["token"]
    assert runtime.inspect(run_id)["run"]["status"] != "succeeded"
    sprint.release(lease, sprint.INTERACTIVE, token=held["token"])
    assert wait_for(runtime, run_id, {"succeeded"})["run"]["status"] == "succeeded"


def test_the_time_it_waits_is_not_its_run_time(tmp_path, lease):
    runtime, _f, workspace, _s, _b = write_then_done(tmp_path, runtime_s=1.0, owner_wait_s=30)
    run_id = runtime.start(RunRequest("page", str(workspace)), own_tree=True)["run_id"]
    first = pending(runtime, run_id)
    time.sleep(1.6)  # longer than the whole runtime limit
    runtime.approve(run_id, first["id"], True)
    assert wait_for(runtime, run_id, {"succeeded", "failed"})["run"]["status"] == "succeeded"


def test_cancel_works_at_once_while_it_waits(tmp_path, lease):
    runtime, _f, workspace, _s, _b = write_then_done(tmp_path, owner_wait_s=3600)
    run_id = runtime.start(RunRequest("page", str(workspace)), own_tree=True)["run_id"]
    pending(runtime, run_id)
    began = time.monotonic()
    runtime.cancel(run_id)
    assert wait_for(runtime, run_id, {"cancelled"}, timeout=2)["run"]["status"] == "cancelled"
    assert time.monotonic() - began < 2
    assert not (workspace / "page.html").exists()


def test_a_wait_has_an_end_and_the_proposed_page_is_kept_readable(tmp_path, lease):
    runtime, _f, workspace, _s, _b = write_then_done(tmp_path, approval_timeout_s=0.2, owner_wait_s=0.6)
    run_id = runtime.start(RunRequest("page", str(workspace)), own_tree=True)["run_id"]
    payload = wait_for(runtime, run_id, {"failed"})
    reason = next(e for e in payload["events"] if e["kind"] == "run.failed")["data"]["reason"]
    assert "approval_expired" in reason and "page.html" in reason and "kept" in reason
    assert not (workspace / "page.html").exists()
    kept = payload["approvals"][0]
    assert kept["status"] == "expired"
    assert PAGE in kept["proposed"]["diff"] or PAGE.splitlines()[-1] in kept["proposed"]["diff"]
    assert kept["proposed"]["arguments"]["content"] == PAGE


def test_an_unattended_run_keeps_the_short_limit(tmp_path, lease):
    runtime, _f, workspace, _s, _b = write_then_done(tmp_path, approval_timeout_s=0.2, owner_wait_s=30)
    run_id = runtime.start(RunRequest("page", str(workspace)))["run_id"]
    payload = wait_for(runtime, run_id, {"failed"})
    reason = next(e for e in payload["events"] if e["kind"] == "run.failed")["data"]["reason"]
    assert "approval_expired" in reason
    assert not (workspace / "page.html").exists()
    # The record keeps the proposal here too.
    assert payload["approvals"][0]["proposed"]["arguments"]["content"] == PAGE
    assert "waiting" not in payload["approvals"][0]


def test_a_screen_approval_keeps_its_two_minutes(tmp_path):
    runtime, _f, _w, _s, _b = make_runtime(tmp_path, [], approval_timeout_s=900, owner_wait_s=7200)
    front = runtime_mod._Control.__new__(runtime_mod._Control)
    front.front = True
    assert runtime._approval_wait(front, "screen") == (120.0, False)
    assert runtime._approval_wait(front, "write") == (7200.0, True)
    back = runtime_mod._Control.__new__(runtime_mod._Control)
    back.front = False
    assert runtime._approval_wait(back, "write") == (900.0, False)


def test_a_question_to_the_owner_waits_too_and_is_then_answered(tmp_path, lease):
    class Model:
        def __init__(self):
            self.n = 0

        def chat(self, messages, _tools, *, on_delta=None, should_cancel=None):
            self.n += 1
            if self.n == 1:
                return ModelReply(tool_calls=[dict(ASK)])
            return ModelReply(text="told: " + str(messages[-1]["content"]))

    runtime, _f, workspace, _s, _b = make_runtime(
        tmp_path, [], model=Model(), approval_timeout_s=0.2, owner_wait_s=30
    )
    run_id = runtime.start(RunRequest("pick", str(workspace)), own_tree=True)["run_id"]
    asked = pending(runtime, run_id)
    time.sleep(0.8)
    assert runtime.inspect(run_id)["run"]["status"] == "awaiting_approval"
    assert sprint.read_lease(lease) is None
    runtime.answer(run_id, asked["id"], "blue")
    done = wait_for(runtime, run_id, {"succeeded"})
    assert "blue" in done["events"][-1]["data"]["text"]


def test_a_restart_fails_a_waiting_run_and_keeps_what_it_proposed(tmp_path, lease):
    runtime, _f, workspace, store, _b = write_then_done(tmp_path, owner_wait_s=3600)
    run_id = runtime.start(RunRequest("page", str(workspace)), own_tree=True)["run_id"]
    pending(runtime, run_id)
    with store.transaction() as c:
        c.execute("UPDATE runs SET owner_pid = 2147483000 WHERE id = ?", (run_id,))
    assert store.reconcile_orphans(1) == 1
    row = runtime.inspect(run_id)["approvals"][0]
    assert row["status"] == "expired" and row["proposed"]["arguments"]["content"] == PAGE
    runtime.cancel(run_id)



"""A run can ask the owner a question, and the owner can steer a run."""
from __future__ import annotations

import threading
import time

import pytest

from faraday_ops.workbench import driver
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.model import ModelCancelled, ModelReply
from faraday_ops.workbench.runtime import RunRequest
from tests.test_workbench_runtime import make_runtime, wait_for

ASK = {"name": "ask_owner", "arguments": {"question": "Which colour?", "choices": ["red", "blue"]}}


def ask_then_echo():
    """Ask once, then repeat the tool's answer as the final text."""

    class Model:
        def __init__(self):
            self.seen: list[list[dict]] = []

        def chat(self, messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            self.seen.append([dict(m) for m in messages])
            if len(self.seen) == 1:
                return ModelReply(tool_calls=[dict(ASK)])
            return ModelReply(text="told: " + str(messages[-1]["content"]))

    return Model()


def start(tmp_path, model, mode="build", **kw):
    runtime, _m, workspace, _store, _bus = make_runtime(tmp_path, [], model=model, **kw)
    run_id = runtime.start(RunRequest("pick", str(workspace), mode=mode))["run_id"]
    return runtime, run_id


def question(runtime, run_id):
    payload = wait_for(runtime, run_id, {"awaiting_approval"})
    return next(a for a in payload["approvals"] if a["status"] == "pending")


def final_text(runtime, run_id, statuses=frozenset({"succeeded"})):
    payload = wait_for(runtime, run_id, set(statuses))
    return payload["events"][-1]["data"]["text"]


@pytest.mark.parametrize("mode", ["build", "plan"])
def test_the_answer_reaches_the_model_and_the_run_continues(tmp_path, mode):
    runtime, run_id = start(tmp_path, ask_then_echo(), mode)
    asked = question(runtime, run_id)
    assert asked["kind"] == "question"
    assert asked["target"] == "Which colour?"
    assert asked["arguments"]["choices"] == ["red", "blue"]
    runtime.answer(run_id, asked["id"], "blue")
    assert "blue" in final_text(runtime, run_id)


def test_an_owner_may_answer_in_their_own_words(tmp_path):
    runtime, run_id = start(tmp_path, ask_then_echo())
    runtime.answer(run_id, question(runtime, run_id)["id"], "green, actually")
    assert "green, actually" in final_text(runtime, run_id)


def test_declining_a_question_does_not_end_the_run(tmp_path):
    runtime, run_id = start(tmp_path, ask_then_echo())
    runtime.approve(run_id, question(runtime, run_id)["id"], "skip")
    assert "did not answer" in final_text(runtime, run_id)


def test_an_unanswered_question_does_not_end_the_run(tmp_path):
    runtime, run_id = start(tmp_path, ask_then_echo(), approval_timeout_s=0.3)
    assert "did not answer" in final_text(runtime, run_id)


def test_cancelling_while_a_question_waits_cancels(tmp_path):
    runtime, run_id = start(tmp_path, ask_then_echo())
    question(runtime, run_id)
    runtime.cancel(run_id)
    wait_for(runtime, run_id, {"cancelled"})


def test_a_question_cannot_be_approved_and_a_tool_cannot_be_answered(tmp_path):
    runtime, run_id = start(tmp_path, ask_then_echo())
    asked = question(runtime, run_id)
    with pytest.raises(WorkbenchError) as bad:
        runtime.approve(run_id, asked["id"], True)
    assert bad.value.code == "invalid_approval"
    runtime.answer(run_id, asked["id"], "red")
    final_text(runtime, run_id)

    class Writer:
        def chat(self, _m, _t, **_k):
            return ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "a.txt", "content": "x"}}])

    runtime2, run2 = start(tmp_path / "two", Writer())
    write = question(runtime2, run2)
    with pytest.raises(WorkbenchError) as wrong:
        runtime2.answer(run2, write["id"], "yes")
    assert wrong.value.code == "not_a_question"
    runtime2.cancel(run2)


@pytest.mark.parametrize("text", ["", "   ", None, 5, "x" * 4001])
def test_an_answer_must_be_short_text(tmp_path, text):
    runtime, run_id = start(tmp_path, ask_then_echo())
    asked = question(runtime, run_id)
    with pytest.raises(WorkbenchError):
        runtime.answer(run_id, asked["id"], text)
    runtime.cancel(run_id)


def test_an_unattended_run_is_told_nobody_is_there(tmp_path):
    runtime, run_id = start(tmp_path, ask_then_echo())
    refused: list[str] = []
    payload = driver.drive(runtime, run_id, timeout_s=5, approve="sandboxed", refused=refused)
    assert payload["run"]["status"] == "succeeded"
    assert any(r.startswith("question") for r in refused)


def test_asking_is_not_open_ended(tmp_path):
    class Nag:
        def chat(self, messages, _t, **_k):
            if "no more questions" in str(messages[-1].get("content")):
                return ModelReply(text="gave up asking")
            return ModelReply(tool_calls=[dict(ASK)])

    runtime, run_id = start(tmp_path, Nag())
    for _ in range(5):
        asked = question(runtime, run_id)
        runtime.answer(run_id, asked["id"], "red")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            rows = {a["id"]: a["status"] for a in runtime.inspect(run_id)["approvals"]}
            if rows[asked["id"]] != "pending" and (
                any(s == "pending" for s in rows.values())
                or runtime.inspect(run_id)["run"]["status"] == "succeeded"
            ):
                break
            time.sleep(0.02)
    assert final_text(runtime, run_id) == "gave up asking"


class Slow:
    """Two model turns; the first waits until the test lets it go."""

    def __init__(self, first):
        self.first, self.go, self.entered = first, threading.Event(), threading.Event()
        self.seen: list[list[dict]] = []

    def chat(self, messages, _tools, *, on_delta=None, should_cancel=None):
        del on_delta
        self.seen.append([dict(m) for m in messages])
        if len(self.seen) == 1:
            self.entered.set()
            while not self.go.wait(0.01):
                if should_cancel is not None and should_cancel():
                    raise ModelCancelled("cancelled")
            return self.first
        return ModelReply(text="second answer")


@pytest.mark.parametrize(
    "first",
    [ModelReply(tool_calls=[{"name": "fs_list", "arguments": {}}]), ModelReply(text="first answer")],
)
def test_a_steered_message_is_seen_before_the_run_ends(tmp_path, first):
    model = Slow(first)
    runtime, run_id = start(tmp_path, model)
    assert model.entered.wait(3)
    runtime.steer(run_id, "use metric units")
    model.go.set()
    assert final_text(runtime, run_id) == "second answer"
    assert any(m["role"] == "user" and "use metric units" in m["content"] for m in model.seen[1])


def test_steering_is_kept_in_the_conversation(tmp_path):
    model = Slow(ModelReply(text="first answer"))
    runtime, run_id = start(tmp_path, model)
    assert model.entered.wait(3)
    runtime.steer(run_id, "use metric units")
    model.go.set()
    final_text(runtime, run_id)
    kinds = [e["kind"] for e in runtime.inspect(run_id)["events"]]
    assert "run.steer" in kinds
    from faraday_ops import paths, session

    row = runtime.inspect(run_id)["run"]
    record = session.load_session(row["session_id"], directory=paths.sessions_dir())
    assert "use metric units" in [m["content"] for m in record["transcript"] if m["role"] == "user"]


def test_a_finished_run_cannot_be_steered(tmp_path):
    runtime, _m, workspace, *_ = make_runtime(tmp_path, [ModelReply(text="done")])
    run_id = runtime.start(RunRequest("x", str(workspace)))["run_id"]
    wait_for(runtime, run_id, {"succeeded"})
    with pytest.raises(WorkbenchError) as late:
        runtime.steer(run_id, "too late")
    assert late.value.status == 409
    with pytest.raises(WorkbenchError):
        runtime.steer("run-nope", "hello")


@pytest.mark.parametrize("text", ["", "  ", None, 7, "x" * 4001])
def test_steering_must_be_short_text(tmp_path, text):
    model = Slow(ModelReply(text="a"))
    runtime, run_id = start(tmp_path, model)
    assert model.entered.wait(3)
    with pytest.raises(WorkbenchError):
        runtime.steer(run_id, text)
    runtime.cancel(run_id)


PRIVATE_WORDS = {"seats": {"private_keywords": ["diagnosis"]}}


def test_private_words_never_reach_a_run_that_may_be_hosted(tmp_path):
    """A hosted model reads what is steered or answered, so it gets the same check as a prompt."""
    model = ask_then_echo()
    runtime, run_id = start(tmp_path, model, cfg=PRIVATE_WORDS)
    asked = question(runtime, run_id)
    for send in (
        lambda: runtime.answer(run_id, asked["id"], "my Diagnosis is x"),
        lambda: runtime.steer(run_id, "my diagnosis is x"),
    ):
        with pytest.raises(WorkbenchError) as refused:
            send()
        assert refused.value.code == "private_text"
    runtime.answer(run_id, asked["id"], "blue")
    final_text(runtime, run_id)
    assert "diagnosis" not in str(model.seen).lower()
    assert "diagnosis" not in str(runtime.inspect(run_id)["events"]).lower()


def test_a_private_run_takes_private_words(tmp_path):
    model = ask_then_echo()
    runtime, run_id = start(tmp_path, model, cfg=PRIVATE_WORDS)
    asked = question(runtime, run_id)
    control = runtime._controls[run_id]
    control.resolution = type("R", (), {"private": True})()
    runtime.answer(run_id, asked["id"], "my diagnosis is x")
    assert "diagnosis" in final_text(runtime, run_id)

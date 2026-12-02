"""An answer that says it cannot do or find something, with nothing looked at, is asked once to look first."""
from __future__ import annotations

import pytest

from faraday_ops import paths
from faraday_ops.workbench import driver, promises
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime


@pytest.mark.parametrize("text", [
    "I can't move files to your desktop, and I can't see the review_models page.",
    "I cannot do that.",
    "I'm unable to find any models in this project.",
    "Unfortunately I don't have access to your desktop.",
    "I do not have a way to list the models you mean.",
    "I could not find any review_models page on your desktop.",
    "Sorry, there is no way for me to move those over.",
])
def test_these_give_up_without_looking(text):
    assert promises.gave_up(text)


@pytest.mark.parametrize("text", [
    "I can't help with passwords or keys; please enter them yourself.",
    "I won't delete the repository history, because that cannot be undone.",
    "I found two models: roach and coaster. I cannot tell which is ready, so which one do you mean?",
    "Done. The tests pass and I changed one file.",
    "To inspect an STL, open it in a slicer. You can't edit it there, but you can rotate and measure it.",
    "I ran the search and could not find a file named review_models.",
    "x" * 1500 + " I can't do that.",
    "",
])
def test_these_do_not(text):
    assert not promises.gave_up(text)


def go(tmp_path, monkeypatch, replies, prompt="move my models to review"):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    runtime, fake, workspace, _s, _b = make_runtime(tmp_path, replies)
    started = runtime.start(RunRequest(prompt, str(workspace)))
    return driver.drive(runtime, started["run_id"], timeout_s=20), fake


def _asked(fake, call):
    return [m["content"] for m in fake.calls[call]["messages"] if m.get("role") == "user" and "look" in str(m["content"]) and "cannot" in str(m["content"]).lower()]


def test_a_first_answer_that_gives_up_is_asked_to_look_once(tmp_path, monkeypatch):
    payload, fake = go(tmp_path, monkeypatch, [
        ModelReply(text="I can't move files to your desktop."),
        ModelReply(tool_calls=[{"name": "fs_list", "arguments": {"path": "."}}]),
        ModelReply(text="I looked: the project holds no models."),
    ])
    assert len(fake.calls) == 3 and _asked(fake, 1)
    done = [e for e in payload["events"] if e.get("kind") == "run.done"]
    assert payload["run"]["status"] == "succeeded" and done and "no models" in done[-1]["data"]["text"]


def test_it_is_asked_only_once_a_second_give_up_is_accepted(tmp_path, monkeypatch):
    payload, fake = go(tmp_path, monkeypatch, [
        ModelReply(text="I can't move files to your desktop."),
        ModelReply(text="I really cannot do that."),
    ])
    assert len(fake.calls) == 2 and payload["run"]["status"] == "succeeded"


def test_an_answer_after_a_tool_call_is_never_asked_again(tmp_path, monkeypatch):
    payload, fake = go(tmp_path, monkeypatch, [
        ModelReply(tool_calls=[{"name": "fs_list", "arguments": {"path": "."}}]),
        ModelReply(text="I can't find any models here."),
    ])
    assert len(fake.calls) == 2 and payload["run"]["status"] == "succeeded"


def test_a_real_refusal_is_not_asked_to_look(tmp_path, monkeypatch):
    payload, fake = go(tmp_path, monkeypatch, [ModelReply(text="I can't help with passwords; type them yourself.")])
    assert len(fake.calls) == 1 and payload["run"]["status"] == "succeeded"


@pytest.mark.parametrize("text", [
    "whats the best way for me to inspect them?",
    "how do I open those",
    "Where are my models?",
    "where did the previews go",
    "can I look at them",
])
def test_these_ask_about_the_made_things(text):
    assert promises.asks_about_made(text)


@pytest.mark.parametrize("text", [
    "fix the failing test in app.js",
    "inspect the css of the header",
    "where is the config loaded",
    "",
    "x" * 300 + " inspect them",
])
def test_these_do_not_ask_about_the_made_things(text):
    assert not promises.asks_about_made(text)


def test_a_question_about_the_made_things_answered_without_looking_is_sent_to_made_things_once(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_EXPORTS", str(tmp_path / "exports"))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    payload, fake = go(tmp_path, monkeypatch, [
        ModelReply(text="Open them in MeshLab or on viewstl.com."),
        ModelReply(tool_calls=[{"name": "made_things", "arguments": {}}]),
        ModelReply(text="They are in the review folder."),
    ], prompt="whats the best way for me to inspect them?")
    assert len(fake.calls) == 3
    assert any("Call `made_things` first" in str(m["content"]) for m in fake.calls[1]["messages"] if m["role"] == "user")
    assert any("answer it in words" in str(m["content"]) for m in fake.calls[1]["messages"] if m["role"] == "user")
    assert payload["run"]["status"] == "succeeded"


def test_it_is_not_nudged_again_nor_after_it_looked(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_EXPORTS", str(tmp_path / "exports"))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    payload, fake = go(tmp_path, monkeypatch, [
        ModelReply(text="Open them in MeshLab."),
        ModelReply(text="Use any viewer."),
    ], prompt="how do I open them")
    assert len(fake.calls) == 2
    payload, fake = go(tmp_path / "b", monkeypatch, [
        ModelReply(tool_calls=[{"name": "made_things", "arguments": {}}]),
        ModelReply(text="They are in the review folder."),
    ], prompt="how do I open them")
    assert len(fake.calls) == 2


def test_it_is_sent_to_made_things_even_after_other_tools_were_used(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_EXPORTS", str(tmp_path / "exports"))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    payload, fake = go(tmp_path, monkeypatch, [
        ModelReply(tool_calls=[{"name": "fs_list", "arguments": {"path": "."}}]),
        ModelReply(text="Open them in a viewer."),
        ModelReply(tool_calls=[{"name": "made_things", "arguments": {}}]),
        ModelReply(text="They are in the review folder."),
    ], prompt="whats the best way for me to inspect them?")
    assert len(fake.calls) == 4 and payload["run"]["status"] == "succeeded"

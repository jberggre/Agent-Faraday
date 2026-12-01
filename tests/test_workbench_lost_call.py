"""A tool call the local server could not read is asked for again in a simpler shape.

Measured 2026-12-01: gemma4 closed a nested list with the wrong bracket, Ollama dropped the call
and answered with nothing (63 tokens, no text), and the same request gave the same nothing five
times out of five. Without the nested-list tool the first try worked.
"""
from __future__ import annotations

import contextlib
import io
import json

import pytest

from faraday_ops.workbench import model as model_mod
from faraday_ops.workbench.tools import ToolRegistry

CFG = {"models": {"workhorse": "m", "local_ollama_host": "http://127.0.0.1:11434", "roster": {"builder": {"model": "m"}}}}
TOOLS = ToolRegistry().tool_definitions()


def _names(payload):
    return {t["function"]["name"] for t in payload.get("tools") or []}


def _reply(content="", calls=None, count=0, reason="stop", thinking=""):
    message = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    if thinking:
        message["thinking"] = thinking
    return json.dumps({"message": message, "done": True, "done_reason": reason, "prompt_eval_count": 100, "eval_count": count}).encode() + b"\n"


@pytest.fixture
def server(monkeypatch):
    sent, answers = [], []

    def urlopen(request, timeout=None):
        sent.append(json.loads(request.data))
        return io.BytesIO(answers.pop(0))

    @contextlib.contextmanager
    def opened(request, timeout, should_cancel):
        yield urlopen(request, timeout), model_mod.interrupt.Held()

    monkeypatch.setattr(model_mod.interrupt, "opened", opened)
    return sent, answers


CALL = [{"function": {"name": "fs_patch", "arguments": {"path": "b.py", "old": "a", "new": "b"}}}]


def _chat(tools=TOOLS, **kwargs):
    return model_mod.OllamaModel(CFG).chat([{"role": "user", "content": "go"}], tools, **kwargs)


def test_a_lost_call_is_asked_for_once_more_without_the_nested_list_tools(server):
    sent, answers = server
    answers += [_reply(count=63), _reply(calls=CALL, count=57)]
    reply = _chat()
    assert [c["name"] for c in reply.tool_calls] == ["fs_patch"]
    assert "fs_multi_edit" in _names(sent[0]) and "fs_multi_edit" not in _names(sent[1])
    assert {"fs_patch", "fs_read", "shell_run"} <= _names(sent[1])
    # Said in the request: without it the model repeated the call from its own history (0 of 17 recovered, 17 of 17 with it).
    assert sent[1]["messages"][:-1] == sent[0]["messages"]
    told = sent[1]["messages"][-1]
    assert told["role"] == "user" and "next step" in told["content"] and "malformed" in told["content"] and "fs_patch" in told["content"]
    assert reply.usage == {"prompt": 200, "completion": 120}


def test_it_asks_again_only_once(server):
    sent, answers = server
    answers += [_reply(count=63), _reply(count=63)]
    reply = _chat()
    assert (reply.text, reply.tool_calls, len(sent)) == ("", [], 2)


@pytest.mark.parametrize("first", [
    _reply(content="hello", count=63),
    _reply(calls=CALL, count=63),
    _reply(count=2),  # it stopped at once: nothing was lost
    _reply(count=63, reason="length"),  # out of room is handled elsewhere
    _reply(count=63, thinking="let me see"),  # it spent its tokens thinking
    _reply(content="<think>let me see</think>", count=63),
])
def test_every_other_reply_is_left_alone(server, first):
    sent, answers = server
    answers.append(first)
    _chat()
    assert len(sent) == 1


def test_it_names_only_tools_that_are_on_offer(server):
    sent, answers = server
    answers += [_reply(count=63), _reply(content="ok", count=5)]
    _chat([t for t in TOOLS if t["function"]["name"] in {"fs_read", "todo_write"}])
    assert "fs_patch" not in sent[1]["messages"][-1]["content"]


def test_nothing_is_asked_again_when_no_tool_can_be_left_out(server):
    sent, answers = server
    answers.append(_reply(count=63))
    plain = [t for t in TOOLS if t["function"]["name"] in {"fs_read", "fs_patch"}]
    _chat(plain)
    assert len(sent) == 1


def test_a_cancelled_run_does_not_ask_again(server):
    sent, answers = server
    answers += [_reply(count=63)]
    seen = []

    def cancel():
        seen.append(1)
        return len(seen) > 2

    with pytest.raises(model_mod.ModelCancelled):
        _chat(should_cancel=cancel)
    assert len(sent) == 1


@pytest.mark.parametrize("name,offered", [("gemma4:12b", False), ("gemma3:27b", False), ("qwen3.6:27b", True)])
def test_gemma_is_not_offered_the_tool_it_cannot_write(server, name, offered):
    # 146 of the 147 calls Ollama dropped in a week were this one; without it, 0 in 30 runs.
    sent, answers = server
    answers.append(_reply(content="ok", count=5))
    model_mod.OllamaModel({"models": {**CFG["models"], "roster": {"builder": {"model": name}}}}).chat([{"role": "user", "content": "go"}], TOOLS)
    assert ("fs_multi_edit" in _names(sent[0])) is offered
    assert "fs_patch" in _names(sent[0])

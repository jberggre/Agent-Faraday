"""Gemini refuses step two of a run unless its signature on step one comes back.

Measured 2026-11-30 (gemini-3.5-flash-lite): HTTP 400 without it, 200 with it.
"""
from __future__ import annotations

from faraday_ops.workbench import model as m
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import RunRequest
from tests.test_workbench_runtime import make_runtime, wait_for

SIG = {"google": {"thought_signature": "abc123"}}
GOOGLE = "https://generativelanguage.googleapis.com/v1beta/openai"
ASSISTANT = {
    "role": "assistant",
    "content": "",
    "tool_calls": [
        {"id": "c1", "type": "function", "extra_content": SIG, "function": {"name": "fs_list", "arguments": "{}"}}
    ],
}


def test_a_streamed_signature_is_kept_with_its_call():
    calls = m._assemble_tool_calls(
        [
            {"index": 0, "extra_content": SIG, "function": {"name": "fs_list", "arguments": ""}},
            {"index": 0, "function": {"arguments": "{}"}},
        ]
    )
    assert calls == [{"name": "fs_list", "arguments": {}, "extra_content": SIG}]


def test_two_whole_calls_without_an_index_stay_two_calls():
    calls = m._assemble_tool_calls(
        [
            {"id": "a", "function": {"name": "fs_list", "arguments": '{"path":"a"}'}},
            {"id": "b", "function": {"name": "fs_read", "arguments": '{"path":"b"}'}},
        ]
    )
    assert [(c["name"], c["arguments"]["path"]) for c in calls] == [("fs_list", "a"), ("fs_read", "b")]


def test_only_google_is_sent_the_signature():
    assert m._openai_messages([ASSISTANT], google=True)[0]["tool_calls"][0]["extra_content"] == SIG
    assert "extra_content" not in m._openai_messages([ASSISTANT])[0]["tool_calls"][0]


def test_a_step_another_model_took_is_marked_for_google():
    call = {k: v for k, v in ASSISTANT["tool_calls"][0].items() if k != "extra_content"}
    out = m._openai_messages([{**ASSISTANT, "tool_calls": [call]}], google=True)[0]["tool_calls"][0]
    assert out["extra_content"] == {"google": {"thought_signature": "skip_thought_signature_validator"}}


def test_only_the_first_of_parallel_calls_is_marked():
    plain = {"id": "c", "type": "function", "function": {"name": "x", "arguments": "{}"}}
    out = m._openai_messages([{**ASSISTANT, "tool_calls": [plain, dict(plain)]}], google=True)[0]["tool_calls"]
    assert "extra_content" in out[0] and "extra_content" not in out[1]


def test_a_lookalike_host_is_not_google():
    assert m._is_google(GOOGLE) is True
    assert m._is_google("https://generativelanguage.googleapis.com.evil.example/v1") is False
    assert m._is_google("http://127.0.0.1:8080/v1") is False


def test_a_local_model_never_sees_it():
    assert "extra_content" not in str(m._ollama_messages([ASSISTANT]) if hasattr(m, "_ollama_messages") else m._local_messages([ASSISTANT]))


def test_a_run_carries_it_to_the_next_step(tmp_path):
    seen = []

    class Recorder(FakeModel):
        def chat(self, messages, tools, **kw):
            seen.append([dict(x) for x in messages])
            return super().chat(messages, tools, **kw)

    model = Recorder([ModelReply(tool_calls=[{"name": "fs_list", "arguments": {}, "extra_content": SIG}]), ModelReply(text="ok")])
    runtime, _f, workspace, *_ = make_runtime(tmp_path, [], model=model)
    run_id = runtime.start(RunRequest("x", str(workspace)))["run_id"]
    wait_for(runtime, run_id, {"succeeded"})
    sent = next(x for x in seen[1] if x.get("tool_calls"))
    assert sent["tool_calls"][0]["extra_content"] == SIG


def test_google_is_offered_but_no_seat_uses_it_until_the_owner_says_so():
    from pathlib import Path

    import yaml

    seats = yaml.safe_load((Path(__file__).parents[1] / "config" / "config.yaml").read_text())["seats"]
    google = seats["chat_providers"]["google-flash-lite"]
    assert google["private_ok"] is False
    assert google["free_tier"] is True
    assert m._is_google(google["base_url"])
    assert "google-flash-lite" not in str(seats["seats"])


def test_a_used_up_limit_is_said_plainly_and_still_hands_over():
    import io
    import urllib.error

    error = urllib.error.HTTPError("https://x", 429, "Too Many", {}, io.BytesIO(b'{\n "error": "' + b"z" * 900 + b'"}'))
    said = m._transport_error(error, "gemini")
    assert isinstance(said, m.ModelUnavailable)
    assert "reached its limit for now" in str(said)
    assert len(str(said)) < 300

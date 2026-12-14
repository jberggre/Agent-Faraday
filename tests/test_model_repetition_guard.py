"""Tests for local model repetition-loop detection and sampler penalties."""
from __future__ import annotations

import json

from faraday_ops.workbench import model as model_mod


class _FakeResponse:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)

    def __iter__(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_trailing_repeat_len_catches_prose_loop_and_ignores_dividers():
    assert model_mod._trailing_repeat_len("-" * 80) == 0
    assert model_mod._trailing_repeat_len("    " * 30) == 0
    unit = "I'll carry out the plan. Let me start by reading the key files."
    loop = unit * 4
    trim = model_mod._trailing_repeat_len(loop)
    assert trim == len(unit) * 3
    assert loop[:-trim] == unit


def test_openai_local_model_sets_repetition_penalties_and_breaks_stream_loop(monkeypatch):
    seen_payloads: list[dict] = []
    loop_chunk = "I'll carry out the plan. Let me start by reading the key files. "

    def fake_opened(request, timeout_s, should_cancel):
        payload = json.loads(request.data.decode("utf-8"))
        seen_payloads.append(payload)
        if len(seen_payloads) == 1:
            lines = [
                f"data: {json.dumps({'choices': [{'delta': {'content': loop_chunk}}]})}\n".encode()
                for _ in range(6)
            ] + [b"data: [DONE]\n"]
        else:
            lines = [
                f"data: {json.dumps({'choices': [{'delta': {'content': 'Done.'}}]})}\n".encode(),
                b"data: [DONE]\n",
            ]
        return _FakeResponse(lines), None

    class _Ctx:
        def __init__(self, resp):
            self.resp = resp

        def __enter__(self):
            return self.resp, None

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(model_mod.interrupt, "opened", lambda req, t, sc: _Ctx(fake_opened(req, t, sc)[0]))
    monkeypatch.setattr(model_mod, "_is_hosted", lambda _spec: False)
    from faraday_ops import gpu as gpu_mod

    monkeypatch.setattr(gpu_mod, "llama_swap_root", lambda _cfg: "")

    client = model_mod.OpenAICompatModel(
        {},
        "builder",
        base_url="http://127.0.0.1:8080/v1",
        model="qwen4:35b-a3b",
    )
    tools = [
        {"type": "function", "function": {"name": "fs_read", "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {"name": "fs_multi_edit", "parameters": {"type": "object", "properties": {"edits": {"type": "array", "items": {"type": "object"}}}}}},
    ]
    reply = client.chat([{"role": "user", "content": "Go"}], tools)
    assert seen_payloads[0]["repeat_penalty"] == 1.1
    assert seen_payloads[0]["presence_penalty"] == 0.4
    assert reply.text == "Done."
    assert len(seen_payloads) == 2

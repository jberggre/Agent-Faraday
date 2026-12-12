"""An OpenAI-compatible /v1/chat/completions provider for the workbench loop."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from faraday_ops.workbench import model as model_mod
from faraday_ops.workbench.model import ModelError, OpenAICompatModel

CHUNKS = [
    {"choices": [{"delta": {"role": "assistant", "content": "Hel"}}]},
    {"choices": [{"delta": {"content": "lo"}}]},
    {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": {"name": "fs_read", "arguments": "{\"pa"}}]}}]},
    {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "th\": \"a.py\"}"}}]}}]},
    {"choices": [{"delta": {"tool_calls": [{"index": 1, "id": "c2", "type": "function", "function": {"name": "fs_list", "arguments": "{}"}}]}}]},
    {"choices": [{"delta": {}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 11, "completion_tokens": 7}},
]


class _Handler(BaseHTTPRequestHandler):
    seen: list[dict] = []

    def log_message(self, *args):
        del args

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length))
        _Handler.seen.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in CHUNKS:
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    _Handler.seen = []
    yield f"http://127.0.0.1:{httpd.server_address[1]}/v1"
    httpd.shutdown()


def test_streams_text_and_assembles_fragmented_tool_calls(server, monkeypatch):
    monkeypatch.setenv("TEST_KEY", "sk-test")
    model = OpenAICompatModel({}, base_url=server, model="qwen", api_key_env="TEST_KEY")
    deltas: list[str] = []
    reply = model.chat(
        [{"role": "user", "content": "hi"}],
        [{"type": "function", "function": {"name": "fs_read", "parameters": {}}}],
        on_delta=deltas.append,
    )
    assert reply.text == "Hello"
    assert deltas == ["Hel", "lo"]
    assert reply.tool_calls == [
        {"name": "fs_read", "arguments": {"path": "a.py"}},
        {"name": "fs_list", "arguments": {}},
    ]
    assert reply.usage == {"prompt": 11, "completion": 7}
    seen = _Handler.seen[0]
    assert seen["path"] == "/v1/chat/completions"
    assert seen["body"]["stream"] is True
    assert seen["body"]["tools"][0]["function"]["name"] == "fs_read"
    assert seen["auth"] == "Bearer sk-test"


def test_an_unreachable_endpoint_is_a_model_error():
    model = OpenAICompatModel({}, base_url="http://127.0.0.1:9/v1", model="x", timeout_s=1)
    with pytest.raises(ModelError):
        model.chat([{"role": "user", "content": "hi"}], [])


def test_the_factory_picks_the_configured_provider(server):
    cfg = {"workbench": {"runtime": {"provider": "openai", "base_url": server, "model": "qwen"}}}
    built = model_mod.build_model(cfg, "builder")
    assert isinstance(built, OpenAICompatModel)
    assert built.model == "qwen"


def test_a_fallback_answers_when_the_first_provider_is_down(server):
    cfg = {
        "workbench": {
            "runtime": {
                "provider": "openai",
                "base_url": "http://127.0.0.1:9/v1",
                "model": "down",
                "model_timeout_s": 1,
                "fallbacks": [{"provider": "openai", "base_url": server, "model": "up"}],
            }
        }
    }
    built = model_mod.build_model(cfg, "builder")
    reply = built.chat([{"role": "user", "content": "hi"}], [])
    assert reply.text == "Hello"
    assert _Handler.seen[-1]["body"]["model"] == "up"


class _Broken(BaseHTTPRequestHandler):
    def log_message(self, *args):
        del args

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))  # unread bytes make macOS reset and drop the reply
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"error": "out of memory"}')


def test_a_provider_error_does_not_fall_through_to_the_next(server):
    broken = ThreadingHTTPServer(("127.0.0.1", 0), _Broken)
    threading.Thread(target=broken.serve_forever, daemon=True).start()
    try:
        cfg = {
            "workbench": {
                "runtime": {
                    "provider": "openai",
                    "base_url": f"http://127.0.0.1:{broken.server_address[1]}/v1",
                    "model": "local",
                    "fallbacks": [{"provider": "openai", "base_url": server, "model": "cloud"}],
                }
            }
        }
        before = len(_Handler.seen)
        with pytest.raises(ModelError) as failed:
            model_mod.build_model(cfg, "builder").chat([{"role": "user", "content": "private code"}], [])
        assert "out of memory" in str(failed.value)
        assert len(_Handler.seen) == before, "the cloud fallback must not see this request"
    finally:
        broken.shutdown()


def test_a_fallback_is_announced(server):
    cfg = {
        "workbench": {
            "runtime": {
                "provider": "openai",
                "base_url": "http://127.0.0.1:9/v1",
                "model": "down",
                "fallbacks": [{"provider": "openai", "base_url": server, "model": "up"}],
            }
        }
    }
    built = model_mod.build_model(cfg, "builder")
    seen = []
    built.on_fallback = seen.append
    built.chat([{"role": "user", "content": "hi"}], [])
    assert seen and seen[0]["to"] == "up" and seen[0]["from"] == "down"


def test_a_call_that_streams_past_its_wall_clock_cap_fails_with_a_reason(monkeypatch) -> None:
    import io
    import urllib.request

    from faraday_ops.workbench import model as model_mod

    chunks = b"".join(b'data: {"choices":[{"delta":{"content":"."}}]}\n' for _ in range(50))

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(model_mod.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Resp(chunks))
    cfg = {"workbench": {"runtime": {"base_url": "http://127.0.0.1:1/v1", "model": "m", "model_call_s": 5}}}
    import pytest

    with pytest.raises(model_mod.ModelError, match="wall-clock cap"):
        model_mod.OpenAICompatModel(cfg, "builder").chat([{"role": "user", "content": "x"}], [])


def test_llama_cpp_provider_resolves_local_and_passes_think_and_truncation(server):
    cfg = {
        "models": {"local_llama_host": server},
        "workbench": {
            "runtime": {
                "provider": "llama_cpp",
                "model": "qwen4:35b-a3b",
                "think": False,
                "max_tokens": 512,
            }
        },
    }
    resolved = model_mod.effective_spec(cfg, cfg["workbench"]["runtime"])
    assert resolved["base_url"] == server
    assert model_mod._is_hosted(resolved, cfg["workbench"]["runtime"]) is False

    built = model_mod.build_model(cfg, "builder")
    assert isinstance(built, OpenAICompatModel)
    reply = built.chat([{"role": "user", "content": "hi"}], [])
    assert reply.truncated is False
    seen = _Handler.seen[-1]["body"]
    assert seen["max_tokens"] == 512
    assert seen["chat_template_kwargs"] == {"enable_thinking": False}
    assert seen["reasoning_effort"] == "none"


def test_finish_reason_length_marks_reply_truncated(monkeypatch):
    import io
    import urllib.request

    chunks = (
        b'data: {"choices":[{"delta":{"content":"cut"}}]}\n\n'
        b'data: {"choices":[{"delta":{},"finish_reason":"length"}],"usage":{"prompt_tokens":5,"completion_tokens":3}}\n\n'
        b"data: [DONE]\n\n"
    )

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Resp(chunks))
    cfg = {"workbench": {"runtime": {"base_url": "http://127.0.0.1:8080/v1", "model": "qwen4:35b-a3b"}}}
    reply = OpenAICompatModel(cfg, "builder").chat([{"role": "user", "content": "hi"}], [])
    assert reply.text == "cut"
    assert reply.truncated is True


def test_local_openai_retries_when_server_drops_a_nested_tool_call(monkeypatch):
    import io
    import urllib.request

    seen_tools: list[list[str]] = []
    streams = iter(
        [
            (
                b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":16}}\n\n'
                b"data: [DONE]\n\n"
            ),
            (
                b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","type":"function","function":{"name":"fs_patch","arguments":"{}"}}]},"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":14,"completion_tokens":8}}\n\n'
                b"data: [DONE]\n\n"
            ),
        ]
    )

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        body = json.loads(req.data.decode("utf-8"))
        seen_tools.append([t["function"]["name"] for t in body.get("tools") or []])
        return _Resp(next(streams))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    tools = [
        {
            "type": "function",
            "function": {
                "name": "fs_multi_edit",
                "parameters": {"type": "object", "properties": {"edits": {"type": "array", "items": {"type": "object"}}}},
            },
        },
        {
            "type": "function",
            "function": {"name": "fs_patch", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}},
        },
    ]
    cfg = {"workbench": {"runtime": {"base_url": "http://127.0.0.1:8080/v1", "model": "qwen4:35b-a3b"}}}
    reply = OpenAICompatModel(cfg, "builder").chat([{"role": "user", "content": "edit"}], tools)
    assert seen_tools == [["fs_multi_edit", "fs_patch"], ["fs_patch"]]
    assert reply.tool_calls == [{"name": "fs_patch", "arguments": {}}]
    assert reply.usage == {"prompt": 24, "completion": 24}


def test_captures_cached_tokens_from_llama_timings_or_prompt_details(monkeypatch):
    import io
    import urllib.request

    streams = iter(
        [
            (
                b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],'
                b'"usage":{"prompt_tokens":1200,"completion_tokens":12},'
                b'"timings":{"cache_n":1140}}\n\n'
                b"data: [DONE]\n\n"
            ),
            (
                b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],'
                b'"usage":{"prompt_tokens":900,"completion_tokens":9,"prompt_tokens_details":{"cached_tokens":750}}}\n\n'
                b"data: [DONE]\n\n"
            ),
        ]
    )

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Resp(next(streams)))
    cfg = {"workbench": {"runtime": {"base_url": "http://127.0.0.1:8080/v1", "model": "qwen4:35b-a3b"}}}
    model = OpenAICompatModel(cfg, "builder")
    r1 = model.chat([{"role": "user", "content": "hi"}], [])
    r2 = model.chat([{"role": "user", "content": "hi2"}], [])
    assert r1.usage == {"prompt": 1200, "completion": 12, "cached": 1140}
    assert r2.usage == {"prompt": 900, "completion": 9, "cached": 750}

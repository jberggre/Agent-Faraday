"""The Anthropic adapter against a local fake SSE server, and the spend ledger."""
from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from faraday_ops.workbench import anthropic_model as am
from faraday_ops.workbench.model import ModelCancelled, ModelError, build_model
from faraday_ops.workbench.spend import SpendLedger, SpendRefused

CFG = {
    "spend": {
        "monthly_cap_usd": 10.0,
        "prices": {"claude-test": {"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.75}},
    }
}


def _sse(*events: dict) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


class _Server:
    def __init__(self, body: bytes, status: int = 200) -> None:
        outer = self
        self.requests: list[dict] = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["content-length"])
                outer.requests.append({"headers": dict(self.headers), "body": json.loads(self.rfile.read(length))})
                self.send_response(status)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                return

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/v1/messages"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


TEXT = _sse(
    {"type": "message_start", "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 0}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text"}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hel"}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "lo"}},
    {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "name": "fs_read", "id": "t1"}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"path":'}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '"a.py"}'}},
    {"type": "message_delta", "usage": {"output_tokens": 7}},
)


@pytest.fixture
def server():
    made = []

    def make(body=TEXT, status=200):
        s = _Server(body, status)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


def _model(url: str, tmp_path: Path, cfg=CFG, monkeypatch=None) -> am.AnthropicModel:
    return am.AnthropicModel(cfg, "builder", base_url=url, model="claude-test", ledger=SpendLedger(cfg, tmp_path / "s.db"))


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-secret")


def test_translation_of_system_tool_calls_and_results() -> None:
    system, msgs = am.to_anthropic(
        [
            {"role": "system", "content": "be brief"},
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "fs_read", "arguments": '{"path": "a"}'}}, {"id": "c2", "function": {"name": "fs_list", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "AAA"},
            {"role": "tool", "tool_call_id": "c2", "content": "BBB"},
        ]
    )
    assert system == [{"type": "text", "text": "be brief"}]
    assert msgs[1]["content"][0] == {"type": "tool_use", "id": "c1", "name": "fs_read", "input": {"path": "a"}}
    assert [b["tool_use_id"] for b in msgs[2]["content"]] == ["c1", "c2"] and len(msgs) == 3


def test_tools_become_input_schema() -> None:
    out = am.tools_to_anthropic([{"type": "function", "function": {"name": "n", "description": "d", "parameters": {"type": "object"}}}])
    assert out == [{"name": "n", "description": "d", "input_schema": {"type": "object"}}]


def test_at_most_three_cache_markers_on_stable_prefix() -> None:
    system = [{"type": "text", "text": "s"}]
    tools = [{"name": "a"}, {"name": "b"}]
    msgs = [{"role": "user", "content": [{"type": "text", "text": "1"}]}, {"role": "assistant", "content": [{"type": "text", "text": "x"}]}, {"role": "user", "content": [{"type": "text", "text": "2"}]}]
    am.with_cache(system, tools, msgs)
    assert "cache_control" in system[0] and "cache_control" in tools[-1] and "cache_control" not in tools[0]
    assert "cache_control" in msgs[0]["content"][-1] and "cache_control" not in msgs[2]["content"][-1]


def test_streaming_text_tool_json_and_cache_usage(server, tmp_path: Path) -> None:
    srv = server()
    seen: list[str] = []
    reply = _model(srv.url, tmp_path).chat([{"role": "user", "content": "hi"}], [], on_delta=seen.append)
    assert "".join(seen) == "hello" and reply.text == "hello"
    assert reply.tool_calls == [{"name": "fs_read", "arguments": {"path": "a.py"}}]
    assert reply.usage["prompt"] == 110 and reply.usage["cache_read"] == 100 and reply.usage["completion"] == 7
    assert {k.lower(): v for k, v in srv.requests[0]["headers"].items()}["x-api-key"] == "sk-test-secret"


def test_the_spend_is_recorded_at_the_cache_rate(server, tmp_path: Path) -> None:
    srv = server()
    model = _model(srv.url, tmp_path)
    model.chat([{"role": "user", "content": "hi"}], [])
    # 10 fresh * 3 + 100 cached * 0.3 + 7 out * 15, per million
    assert model.ledger.month_total() == pytest.approx((10 * 3 + 100 * 0.3 + 7 * 15) / 1e6)


def test_missing_key_names_the_variable_not_a_value(server, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(ModelError, match="ANTHROPIC_API_KEY") as err:
        _model(server().url, tmp_path).chat([{"role": "user", "content": "hi"}], [])
    assert "sk-" not in str(err.value)


def test_http_error_carries_provider_detail(server, tmp_path: Path) -> None:
    srv = server(b'{"error":{"message":"bad key"}}', status=401)
    with pytest.raises(ModelError, match="401"):
        _model(srv.url, tmp_path).chat([{"role": "user", "content": "hi"}], [])


def test_cancel_raises_model_cancelled(server, tmp_path: Path) -> None:
    with pytest.raises(ModelCancelled):
        _model(server().url, tmp_path).chat([{"role": "user", "content": "hi"}], [], should_cancel=lambda: True)


def test_cancel_closes_blocked_connection_promptly(tmp_path: Path) -> None:
    import time
    from http.server import BaseHTTPRequestHandler, HTTPServer

    release = threading.Event()
    entered = threading.Event()

    class HangingHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            entered.set()
            release.wait(timeout=5.0)

        def log_message(self, *a):
            return

    httpd = HTTPServer(("127.0.0.1", 0), HangingHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        cancel = threading.Event()

        def flip() -> None:
            entered.wait(timeout=2.0)
            time.sleep(0.05)
            cancel.set()

        threading.Thread(target=flip, daemon=True).start()
        model = am.AnthropicModel(
            CFG,
            "builder",
            base_url=f"http://127.0.0.1:{httpd.server_port}/v1/messages",
            model="claude-test",
            timeout_s=5.0,
            ledger=SpendLedger(CFG, tmp_path / "s.db"),
        )
        started = time.monotonic()
        with pytest.raises(ModelCancelled):
            model.chat([{"role": "user", "content": "hi"}], [], should_cancel=cancel.is_set)
        elapsed = time.monotonic() - started
        assert elapsed < 2.0
    finally:
        release.set()
        httpd.shutdown()
        httpd.server_close()


def test_no_cap_refuses_hosted(tmp_path: Path) -> None:
    ledger = SpendLedger({"spend": {"prices": CFG["spend"]["prices"]}}, tmp_path / "s.db")
    with pytest.raises(SpendRefused, match="monthly_cap_usd"):
        ledger.check("claude-test")


def test_unpriced_model_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SpendRefused, match="no price"):
        SpendLedger(CFG, tmp_path / "s.db").check("claude-unknown")


def test_refuses_at_the_cap_and_warns_at_eighty_percent(tmp_path: Path) -> None:
    ledger = SpendLedger({"spend": {**CFG["spend"], "monthly_cap_usd": 1.0}}, tmp_path / "s.db")
    ledger.record("claude-test", {"prompt": 0, "completion": 55_000})  # $0.825
    assert ledger.status()["warn"] is True
    ledger.check("claude-test")
    ledger.record("claude-test", {"prompt": 0, "completion": 15_000})
    with pytest.raises(SpendRefused, match="cap reached"):
        ledger.check("claude-test")


def test_month_rollover_starts_at_zero(tmp_path: Path) -> None:
    now = [datetime(2026, 11, 30, tzinfo=UTC)]
    ledger = SpendLedger(CFG, tmp_path / "s.db", clock=lambda: now[0])
    ledger.record("claude-test", {"prompt": 0, "completion": 100_000})
    assert ledger.month_total() > 0
    now[0] = datetime(2026, 12, 1, tzinfo=UTC)
    assert ledger.month_total() == 0


def test_hosted_fallback_is_ignored_without_allow_hosted(tmp_path: Path) -> None:
    cfg = {
        "workbench": {"runtime": {"provider": "ollama", "model": "m", "host": "http://127.0.0.1:1", "fallbacks": [{"provider": "anthropic", "model": "claude-test"}]}},
        **CFG,
    }
    model = build_model(cfg, "builder")
    assert any("allow_hosted" in note for note in model.skipped_fallbacks)
    assert not hasattr(model, "models")

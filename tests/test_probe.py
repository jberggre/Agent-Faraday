"""Hermetic tests for faraday_ops.probe (Ollama + OpenAI/llama-server backends)."""
from __future__ import annotations

from typing import Any

from faraday_ops import probe


def test_build_openai_chat_payload_defaults_and_think() -> None:
    payload = probe.build_openai_chat_payload("qwen4:35b-a3b", [{"role": "user", "content": "hi"}])
    assert payload["stream"] is False
    assert payload["cache_prompt"] is False
    assert payload["model"] == "qwen4:35b-a3b"
    assert payload["max_tokens"] == probe.MAX_TOKENS
    assert "tools" not in payload
    assert "chat_template_kwargs" not in payload

    off_payload = probe.build_openai_chat_payload(
        "qwen4:35b-a3b",
        [{"role": "user", "content": "hi"}],
        tools=[probe.TOOL_SCHEMA],
        think=False,
    )
    assert off_payload["tools"] == [probe.TOOL_SCHEMA]
    assert off_payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert off_payload["reasoning_effort"] == "none"

    on_payload = probe.build_openai_chat_payload(
        "deepseek-r1:14b", [{"role": "user", "content": "hi"}], think=True
    )
    assert on_payload["chat_template_kwargs"] == {"enable_thinking": True}
    assert "reasoning_effort" not in on_payload


def test_normalize_openai_reply_handles_nulls_and_empty_choices() -> None:
    empty = probe.normalize_openai_reply({"choices": [], "usage": None, "timings": None})
    assert empty == {
        "message": {"content": "", "thinking": "", "tool_calls": []},
        "eval_count": 0,
        "prompt_eval_count": 0,
        "timings": {},
    }

    tool_reply = probe.normalize_openai_reply(
        {
            "choices": [
                {
                    "message": {
                        "content": None,
                        "reasoning_content": None,
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": "lookup_count",
                                    "arguments": '{"name": "build_server", "kind": "disk"}',
                                },
                            }
                        ],
                    }
                }
            ],
            "usage": {"prompt_tokens": 22, "completion_tokens": 11},
            "timings": {"prompt_per_second": 410.5, "predicted_per_second": 38.2},
        }
    )
    ok, reason = probe.check_tool(tool_reply)
    assert ok, reason
    assert probe._extract_tps(tool_reply) == (410.5, 38.2)


def test_probe_run_openai_backend_mocked(monkeypatch: Any, tmp_path: Any) -> None:
    calls: list[tuple[str, dict[str, Any] | None]] = []

    def fake_request(url: str, payload: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
        calls.append((url, payload))
        if url.endswith("/api/ps"):
            return {"models": []}
        if url.endswith("/api/models/unload"):
            return {"ok": True}
        assert url == "http://127.0.0.1:8080/v1/chat/completions"
        assert payload is not None
        assert payload["cache_prompt"] is False
        user_text = payload["messages"][0]["content"]
        if payload.get("tools"):
            msg: dict[str, Any] = {
                "content": "",
                "tool_calls": [
                    {
                        "type": "function",
                        "function": {
                            "name": "lookup_count",
                            "arguments": '{"name": "build_server", "kind": "disk"}',
                        },
                    }
                ],
            }
        elif "Route one request" in user_text:
            msg = {"content": '{"agent": "builder", "task": "verified_artifact"}'}
        elif "Alice Chen" in user_text:
            msg = {"content": '{"name": "Alice Chen", "count": 5, "deadline": "2026-12-04"}'}
        else:
            msg = {"content": "ready"}
        return {
            "choices": [{"message": msg}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 12},
            "timings": {"prompt_per_second": 500.0, "predicted_per_second": 42.5},
        }

    vram_seq = iter([{"used_mib": 950, "total_mib": 16376, "temp_c": 34}, {"used_mib": 12450, "total_mib": 16376, "temp_c": 41}])
    monkeypatch.setattr(probe, "_request", fake_request)
    monkeypatch.setattr(probe, "vram_mib", lambda: next(vram_seq))

    cfg = {"models": {"local_llama_host": "http://127.0.0.1:8080/v1"}}
    report = probe.run(
        cfg,
        "qwen4:35b-a3b",
        context=32768,
        trials=2,
        think=False,
        backend="openai",
    )
    assert report["backend"] == "openai"
    assert report["load"]["prompt_tok_s"] == 500.0
    assert report["load"]["decode_tok_s"] == 42.5
    assert report["load"]["vram_delta_mib"] == 11500
    assert report["json"]["passed"] == 4
    assert report["json"]["of"] == 4
    assert report["json"]["mean_decode_tok_s"] == 42.5
    assert report["tools"]["passed"] == 2
    assert report["tools"]["of"] == 2
    assert "##" not in probe.markdown(report)
    assert "`openai`" in probe.markdown(report)
    saved = probe.save(cfg, report, directory=tmp_path)
    assert saved.is_file()

"""Hermetic tests for Telegram multi-model routing, app_wrapper integration, and sendPhoto image handoff."""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from app_wrapper.config import load_registry
from app_wrapper.drivers.base import BaseAppDriver, WrapperErrorCode, WrapperResult
from app_wrapper.router.dispatcher import FaradayDispatcher
from faraday_ops import gateway, gateway_routing
from faraday_ops.notify import NotifyError
from faraday_ops.safety.outbound_guard import OutboundBlockedError


class MediaReplies:
    """Fake Telegram sender recording both text messages and sendPhoto uploads."""

    delivers = True

    def __init__(self, *, photo_error: Exception | None = None) -> None:
        self.sent: list[tuple[int, str]] = []
        self.marked: list[tuple[int, str, dict[str, Any]]] = []
        self.photos: list[tuple[int, str, str]] = []
        self.photo_error = photo_error

    def __call__(self, chat_id: int, text: str) -> None:
        self.sent.append((chat_id, text))

    def send_message(self, chat_id: int, text: str, *, reply_markup: dict[str, Any]) -> None:
        self.marked.append((chat_id, text, reply_markup))

    def send_photo(self, chat_id: int, photo_path: str | Path, *, caption: str = "") -> None:
        if self.photo_error is not None:
            raise self.photo_error
        self.photos.append((chat_id, str(photo_path), caption))


class _FakeDriver(BaseAppDriver):
    def __init__(self, app_name: str, result: WrapperResult) -> None:
        self.app_name = app_name
        self.result = result
        self.calls: list[tuple[str, str, str]] = []

    async def run(self, prompt: str, action: str = "chat", session_mode: str = "ephemeral") -> WrapperResult:
        self.calls.append((prompt, action, session_mode))
        return self.result

    async def health_check(self) -> bool:
        return True


def _update(update_id: int, text: str, *, sender: int = 7, chat: int = 7) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "from": {"id": sender, "is_bot": False},
            "chat": {"id": chat, "type": "private"},
            "text": text,
        },
    }


@pytest.fixture()
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("FARADAY_TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("FARADAY_TELEGRAM_OWNER_IDS", raising=False)
    monkeypatch.delenv("FARADAY_TELEGRAM_OWNER_ID", raising=False)
    return {
        "daemon": {"telegram": {"owner_ids": [7]}},
        "offload": {
            "secrets_file": str(tmp_path / "no-secrets.env"),
            "providers": [{"name": "claude"}, {"name": "qwen"}, {"name": "faraday-gemma"}],
        },
        "models": {"local_ollama_host": "http://127.0.0.1:11434"},
        "gateway": {"facts": False},
    }


def _tiny_png(path: Path) -> Path:
    path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfake-png-bytes")
    return path


def test_models_catalog_lists_wrapped_offload_and_ollama(cfg: dict[str, Any]) -> None:
    res = gateway_routing.route_and_execute(
        cfg,
        "/models",
        ollama_models_loader=lambda _ep: ["gemma4:12b", "qwen4:35b-a3b"],
    )
    assert res is not None and res["ok"] is True
    assert "gemini_web" in res["text"]
    assert "copilot_web" in res["text"]
    assert "claude, qwen, faraday-gemma" in res["text"]
    assert "gemma4:12b, qwen4:35b-a3b" in res["text"]


def test_slash_and_natural_language_routing_across_providers_and_ollama(cfg: dict[str, Any]) -> None:
    disp = FaradayDispatcher(
        registry=load_registry(),
        drivers={
            "gemini_web": _FakeDriver("gemini_web", WrapperResult(app="gemini_web", text="GEMINI_OK")),
            "copilot_web": _FakeDriver("copilot_web", WrapperResult(app="copilot_web", text="COPILOT_OK")),
            "local_ollama": _FakeDriver("local_ollama", WrapperResult(app="local_ollama", text="LOCAL_OK")),
        },
        permission_mode="Smart",
    )
    offload_calls: list[tuple[str, str]] = []
    ollama_calls: list[tuple[str, str, str]] = []

    def fake_offload(c: dict[str, Any], name: str, prompt: str, **_kw: Any) -> dict[str, Any]:
        offload_calls.append((name, prompt))
        return {"ok": True, "provider": name, "stdout": f"{name.upper()}:{prompt}"}

    def fake_ollama(ep: str, model: str, prompt: str) -> str:
        ollama_calls.append((ep, model, prompt))
        return f"OLLAMA({model}):{prompt}"

    def route_fn(c: dict[str, Any], text: str) -> dict[str, Any] | None:
        return gateway_routing.route_and_execute(
            c,
            text,
            dispatcher=disp,
            offload_runner=fake_offload,
            ollama_runner=fake_ollama,
            ollama_models_loader=lambda _ep: ["gemma4:12b", "qwen4:35b-a3b"],
        )

    replies = MediaReplies()

    # 1. /gemini
    out1 = gateway.handle_update(cfg, _update(1, "/gemini Reply OK"), send=replies, route_model=route_fn)
    assert out1["action"] == "routed" and out1["model"] == "gemini_web"

    # 2. /copilot
    out2 = gateway.handle_update(cfg, _update(2, "/copilot latest news"), send=replies, route_model=route_fn)
    assert out2["action"] == "routed" and out2["model"] == "copilot_web"

    # 3. /local
    out3 = gateway.handle_update(cfg, _update(3, "/local check disk"), send=replies, route_model=route_fn)
    assert out3["action"] == "routed" and out3["model"] == "local_ollama"

    # 4. /model <offload provider> and /claude shortcut
    out4 = gateway.handle_update(cfg, _update(4, "/claude review this diff"), send=replies, route_model=route_fn)
    assert out4["route"] == "offload" and out4["model"] == "claude"
    out5 = gateway.handle_update(cfg, _update(5, "/model qwen write tests"), send=replies, route_model=route_fn)
    assert out5["route"] == "offload" and out5["model"] == "qwen"

    # 5. /model <ollama model> & natural language "ask gemini ..." / "use gemma4:12b to ..."
    out6 = gateway.handle_update(cfg, _update(6, "/model gemma4:12b explain locks"), send=replies, route_model=route_fn)
    assert out6["route"] == "ollama" and out6["model"] == "gemma4:12b"
    out7 = gateway.handle_update(cfg, _update(7, "Ask Gemini what is the speed of light"), send=replies, route_model=route_fn)
    assert out7["route"] == "app_wrapper" and out7["model"] == "gemini_web"
    out8 = gateway.handle_update(cfg, _update(8, "Use gemma4:12b to summarize RAM"), send=replies, route_model=route_fn)
    assert out8["route"] == "ollama" and out8["model"] == "gemma4:12b"

    # 6. Unknown target returns helpful message without crashing
    out9 = gateway.handle_update(cfg, _update(9, "/model does_not_exist hi"), send=replies, route_model=route_fn)
    assert out9["route"] == "unknown_target" and "/models" in out9["reply"]

    assert ("claude", "review this diff") in offload_calls
    assert ("qwen", "write tests") in offload_calls
    assert len(ollama_calls) == 2
    assert len(replies.sent) == 9


def test_image_handoff_short_caption_long_caption_multiple_and_natural_language(
    cfg: dict[str, Any], tmp_path: Path
) -> None:
    png1 = _tiny_png(tmp_path / "cactus1.png")
    png2 = _tiny_png(tmp_path / "cactus2.png")

    disp_short = FaradayDispatcher(
        registry=load_registry(),
        drivers={
            "gemini_web": _FakeDriver(
                "gemini_web",
                WrapperResult(app="gemini_web", text="Here is your neon cactus.", artifacts=[str(png1)]),
            )
        },
        permission_mode="Smart",
    )
    replies1 = MediaReplies()
    out1 = gateway.handle_update(
        cfg,
        _update(10, "/img A neon cactus"),
        send=replies1,
        route_model=lambda c, t: gateway_routing.route_and_execute(c, t, dispatcher=disp_short),
    )
    assert out1["action"] == "routed"
    assert out1["photos_delivered"] == 1
    assert out1["artifacts"] == [str(png1)]
    # Short caption is attached directly to sendPhoto with zero redundant text message
    assert replies1.photos == [(7, str(png1), "Here is your neon cactus.")]
    assert replies1.sent == []

    # Natural language image generation + multiple images + >1024 char text
    long_text = "A" * 1200
    disp_multi = FaradayDispatcher(
        registry=load_registry(),
        drivers={
            "gemini_web": _FakeDriver(
                "gemini_web",
                WrapperResult(app="gemini_web", text=long_text, artifacts=[str(png1), str(png2)]),
            )
        },
        permission_mode="Smart",
    )
    replies2 = MediaReplies()
    out2 = gateway.handle_update(
        cfg,
        _update(11, "Generate an image of a retro robot"),
        send=replies2,
        route_model=lambda c, t: gateway_routing.route_and_execute(c, t, dispatcher=disp_multi),
    )
    assert out2["photos_delivered"] == 2
    assert len(replies2.sent) == 1
    assert replies2.photos == [
        (7, str(png1), "Generated image 1/2"),
        (7, str(png2), "Generated image 2/2"),
    ]
    # Verify persisted in session transcript
    sess = gateway.load_session(cfg, 7)
    assert sess["messages"][-1]["artifacts"] == [str(png1), str(png2)]


def test_send_photo_multipart_http_and_outbound_guard(
    cfg: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    png = _tiny_png(tmp_path / "shot.png")
    captured: dict[str, Any] = {}

    class _FakeResp:
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps({"ok": True, "result": {"message_id": 99}}).encode("utf-8")

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0) -> _FakeResp:
        captured["url"] = req.full_url
        captured["content_type"] = req.headers.get("Content-type") or req.headers.get("Content-Type")
        captured["body"] = req.data
        captured["timeout"] = timeout
        return _FakeResp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    env = {"FARADAY_TELEGRAM_TOKEN": "12345:test-token-do-not-leak"}

    # Safe caption uploads cleanly via multipart/form-data
    resp = gateway.send_photo(7, png, caption="Cactus icon", environ=env, cfg=cfg)
    assert resp["ok"] is True
    assert captured["url"].endswith("/sendPhoto")
    assert "multipart/form-data; boundary=" in str(captured["content_type"])
    assert b"fake-png-bytes" in captured["body"]
    assert b"Cactus icon" in captured["body"]

    # Outbound guard blocks sensitive SSN pattern before network call
    with pytest.raises(OutboundBlockedError):
        gateway.send_photo(7, png, caption="My SSN is 123-45-6789", environ=env, cfg=cfg)


def test_send_photo_failure_falls_back_to_text_notice(cfg: dict[str, Any], tmp_path: Path) -> None:
    png = _tiny_png(tmp_path / "fail.png")
    disp = FaradayDispatcher(
        registry=load_registry(),
        drivers={
            "gemini_web": _FakeDriver(
                "gemini_web",
                WrapperResult(app="gemini_web", text="Generated caption", artifacts=[str(png)]),
            )
        },
        permission_mode="Smart",
    )
    replies = MediaReplies(photo_error=NotifyError("HTTP 413"))
    out = gateway.handle_update(
        cfg,
        _update(20, "/img test fail"),
        send=replies,
        route_model=lambda c, t: gateway_routing.route_and_execute(c, t, dispatcher=disp),
    )
    assert out["delivered"] is False
    assert out["photos_delivered"] == 0
    assert "Image delivery failed" in replies.sent[0][1]


def test_circuit_fallback_owner_gate_and_allowlist_preservation(cfg: dict[str, Any]) -> None:
    disp = FaradayDispatcher(
        registry=load_registry(),
        drivers={
            "gemini_web": _FakeDriver(
                "gemini_web",
                WrapperResult(app="gemini_web", error_code=WrapperErrorCode.AUTH_REQUIRED, error_message="login"),
            ),
            "copilot_web": _FakeDriver(
                "copilot_web",
                WrapperResult(app="copilot_web", text="COPILOT_FALLBACK"),
            ),
        },
        permission_mode="Smart",
    )
    replies = MediaReplies()
    routed_fb = gateway.handle_update(
        cfg,
        _update(30, "/gemini hello"),
        send=replies,
        route_model=lambda c, t: gateway_routing.route_and_execute(c, t, dispatcher=disp),
    )
    assert routed_fb["action"] == "routed"
    assert routed_fb["model"] == "copilot_web"
    assert routed_fb["fallback_used"] is True
    assert replies.sent[-1] == (7, "COPILOT_FALLBACK")

    # Destructive / owner-only requests NEVER bypass requires_owner()
    queued = gateway.handle_update(
        cfg,
        _update(31, "Use claude to delete the production database"),
        send=replies,
    )
    assert queued["action"] == "queued"

    # Non-allowlisted stranger still rejected in poll_once
    class _OneTransport:
        def get_updates(self, offset: int, *, limit: int = 20, timeout_s: int = 0) -> list[dict]:
            del offset, limit, timeout_s
            return [_update(32, "/gemini secret", sender=999, chat=999)]

    res = gateway.poll_once(cfg, _OneTransport(), send=replies)
    assert res["rejected"] == 1
    assert res["outcomes"][0]["reason"] == "sender_not_allowlisted"


def test_persistent_background_loop_reuses_same_event_loop_across_turns() -> None:
    import asyncio

    async def get_loop_id() -> int:
        return id(asyncio.get_running_loop())

    id1 = gateway_routing._run_async(get_loop_id())
    id2 = gateway_routing._run_async(get_loop_id())
    assert id1 == id2


def test_colon_target_non_hijack_draw_phrases_and_prompt_preservation(cfg: dict[str, Any]) -> None:
    disp = FaradayDispatcher(
        registry=load_registry(),
        drivers={
            "gemini_web": _FakeDriver("gemini_web", WrapperResult(app="gemini_web", text="4")),
        },
        permission_mode="Smart",
    )
    replies = MediaReplies()

    # 1. "ask gemini: what is 2+2?" strips trailing colon and hits gemini_web instead of Ollama 404
    out_colon = gateway_routing.route_and_execute(
        cfg,
        "ask gemini: what is 2+2?",
        dispatcher=disp,
        ollama_models_loader=lambda _ep: ["gemma4:12b"],
    )
    assert out_colon is not None and out_colon["ok"] is True and out_colon["model"] == "gemini_web"

    # 2. Normal English "ask mom: what time is dinner?" does NOT hijack into Ollama
    assert (
        gateway_routing.parse_route_request(
            cfg,
            "ask mom: what time is dinner?",
            ollama_models_loader=lambda _ep: ["gemma4:12b"],
        )
        is None
    )

    # 3. "draw a cat" & "create a logo for Faraday" preserve full visual intent prompt
    p_draw = gateway_routing.parse_route_request(cfg, "draw a cat")
    assert p_draw is not None and p_draw["action"] == "image_generation" and "draw a cat" in p_draw["prompt"].lower()
    p_logo = gateway_routing.parse_route_request(cfg, "Please create a logo for Faraday")
    assert p_logo is not None and p_logo["action"] == "image_generation"
    assert "logo" in p_logo["prompt"].lower()

    # 4. Read-only Q&A wrapped prompts containing "deploy" route cleanly instead of hitting requires_owner()
    out_deploy = gateway.handle_update(
        cfg,
        _update(40, "/gemini how do I deploy Docker?"),
        send=replies,
        route_model=lambda c, t: gateway_routing.route_and_execute(c, t, dispatcher=disp),
    )
    assert out_deploy["action"] == "routed"

    # 5. Offload uses state="review" and falls back to local Ollama when offload is disabled
    seen_states: list[str] = []

    def disabled_offload(c: dict[str, Any], name: str, prompt: str, **kw: Any) -> dict[str, Any]:
        del c, name, prompt
        seen_states.append(str(kw.get("state") or ""))
        return {"ok": False, "reason": "offload_disabled"}

    out_qwen = gateway_routing.route_and_execute(
        cfg,
        "/qwen summarize quicksort",
        offload_runner=disabled_offload,
        ollama_runner=lambda _ep, model, _p: f"LOCAL:{model}",
        ollama_models_loader=lambda _ep: ["gemma4:12b", "qwen4:35b-a3b"],
    )
    assert seen_states == ["review"]
    assert out_qwen is not None and out_qwen["ok"] is True
    assert out_qwen["route"] == "ollama" and out_qwen["model"] == "qwen4:35b-a3b" and out_qwen["fallback_used"] is True

    # 6. Unknown target returns ok=False and bare /model shows valid example
    unk = gateway_routing.route_and_execute(cfg, "/model missing_xyz hi", ollama_models_loader=lambda _ep: ["gemma4:12b"])
    assert unk is not None and unk["ok"] is False and unk["error_code"] == "UNKNOWN_TARGET"
    bare = gateway_routing.route_and_execute(cfg, "/model gemma4:12b")
    assert bare is not None and "/model gemma4:12b " in bare["text"]


def test_outbound_guard_photo_retries_build_prompt_and_live_facts(
    cfg: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. live_facts never raises UnboundLocalError when extension has brief_fn=None
    from types import SimpleNamespace
    from faraday_ops import plugin_api

    monkeypatch.setattr(plugin_api, "active", lambda: SimpleNamespace(gateway_extensions={"x": SimpleNamespace(brief_fn=None)}))
    assert gateway.live_facts(cfg) == ""

    # 2. build_prompt keeps newest messages even if an older message was huge
    session = {
        "messages": [
            {"role": "assistant", "text": "OLD_" + ("x" * 3900)},
            {"role": "user", "text": "RECENT_Q"},
            {"role": "assistant", "text": "RECENT_A"},
        ]
    }
    built = gateway.build_prompt(session, "NEW_Q")
    assert "RECENT_Q" in built and "RECENT_A" in built

    # 3. _deliver catches OutboundBlockedError gracefully without crashing poll_once
    replies = MediaReplies()
    out_blk = gateway.handle_update(
        cfg,
        _update(41, "/gemini leak"),
        send=replies,
        route_model=lambda _c, _t: {
            "ok": True,
            "text": "My SSN is 123-45-6789",
            "artifacts": [],
            "route": "app_wrapper",
            "model": "gemini_web",
            "fallback_used": False,
            "error_code": "NONE",
        },
    )
    assert out_blk["action"] == "routed"

    # Real send() enforcing outbound_guard must trigger graceful OutboundBlockedError handling in _deliver
    class _BlockingSender:
        def __init__(self) -> None:
            self.sent: list[str] = []

        def __call__(self, _cid: int, text: str) -> None:
            from faraday_ops.safety.outbound_guard import enforce_outbound_guard

            enforce_outbound_guard(text, channel="telegram", cfg=cfg)
            self.sent.append(text)

    blk_sender = _BlockingSender()
    out_caught = gateway._deliver(blk_sender, 7, "SSN 123-45-6789", update_id=42, action="routed", at="now")
    assert out_caught["delivered"] is False
    assert any("Blocked by outbound safety guard" in m for m in blk_sender.sent)

    # 4. send_photo sanitizes filename & retries 429 before succeeding
    bad_png = _tiny_png(tmp_path / 'bad";\r\nname.png')
    attempts = {"n": 0}
    captured_bodies: list[bytes] = []

    class _FakeResp:
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps({"ok": True, "result": {"message_id": 100}}).encode("utf-8")

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0) -> _FakeResp:
        del timeout
        attempts["n"] += 1
        captured_bodies.append(req.data or b"")
        if attempts["n"] == 1:
            import io
            import urllib.error

            raise urllib.error.HTTPError(
                req.full_url,
                429,
                "Too Many Requests",
                {},
                io.BytesIO(json.dumps({"parameters": {"retry_after": 0}}).encode("utf-8")),
            )
        return _FakeResp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(gateway.time, "sleep", lambda _s: None)
    resp = gateway.send_photo(7, bad_png, caption="ok", environ={"FARADAY_TELEGRAM_TOKEN": "123:tok"}, cfg=cfg)
    assert resp["ok"] is True
    assert attempts["n"] == 2
    assert b'filename="bad____name.png"' in captured_bodies[-1]

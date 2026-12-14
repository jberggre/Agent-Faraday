"""Unit tests for fast-path prefixes and Ollama Pydantic schema routing."""
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from app_wrapper.router._ollama import resolve_ollama_model
from app_wrapper.router.intent_router import IntentRouter


@pytest.mark.asyncio
async def test_fast_path_prefixes_route_at_zero_latency() -> None:
    async def fail_if_called(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("Ollama HTTP endpoint must not be called for fast-path prefixes")

    client = httpx.AsyncClient(transport=httpx.MockTransport(fail_if_called))
    router = IntentRouter(http_client=client)

    try:
        r1 = await router.route("/gemini Explain TCP congestion control")
        assert (r1.app, r1.action, r1.prompt) == ("gemini_web", "chat", "Explain TCP congestion control")

        r2 = await router.route("  /IMG   neon cactus icon  ", session_mode="sticky")
        assert (r2.app, r2.action, r2.session_mode, r2.prompt) == (
            "gemini_web",
            "image_generation",
            "sticky",
            "neon cactus icon",
        )

        r3 = await router.route("/copilot latest Linux kernel release")
        assert (r3.app, r3.action, r3.prompt) == ("copilot_web", "quick_search", "latest Linux kernel release")

        r4 = await router.route("/local write a bash backup script")
        assert (r4.app, r4.action, r4.prompt) == ("local_ollama", "coding", "write a bash backup script")
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_preferred_app_skips_ollama_and_flags_desktop_native() -> None:
    router = IntentRouter()
    res = await router.route("Open LibreOffice Calc", preferred_app="desktop_native")
    assert res.app == "desktop_native"
    assert res.action == "gui_automation"
    assert res.requires_approval is True

    with pytest.raises(ValueError, match="Unknown preferred_app"):
        await router.route("hi", preferred_app="nonexistent_app")


@pytest.mark.asyncio
async def test_ollama_schema_routing_payload_and_validation() -> None:
    captured: dict[str, Any] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["payload"] = json.loads(request.content.decode("utf-8"))
        decision = {
            "app": "copilot_web",
            "action": "quick_search",
            "session_mode": "ephemeral",
            "requires_approval": False,
            "prompt": "What happened in Formula 1 today?",
            "reason": "Fast news lookup fits copilot_web.",
        }
        return httpx.Response(200, json={"response": json.dumps(decision)})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = IntentRouter(http_client=client)
    try:
        out = await router.route("What happened in Formula 1 today?")
        assert out.app == "copilot_web"
        assert out.action == "quick_search"
        assert captured["url"].endswith("/api/generate")
        assert captured["payload"]["stream"] is False
        assert captured["payload"]["think"] is False
        assert captured["payload"]["options"] == {"temperature": 0.0}
        assert captured["payload"]["format"]["properties"]["app"]["enum"] == [
            "gemini_web",
            "copilot_web",
            "local_ollama",
        ]
        assert "gemini_web" in captured["payload"]["prompt"]
        assert "copilot_web" in captured["payload"]["prompt"]
        # desktop_native is disabled in registry.json so it should not appear as enabled
        assert "- desktop_native" not in captured["payload"]["prompt"]
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_ollama_desktop_native_forces_requires_approval() -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        decision = {
            "app": "desktop_native",
            "action": "gui_automation",
            "session_mode": "ephemeral",
            "requires_approval": False,
            "prompt": "Click Save in GIMP",
            "reason": "Native desktop action.",
        }
        return httpx.Response(200, json={"response": json.dumps(decision)})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = IntentRouter(http_client=client)
    try:
        out = await router.route("Click Save in GIMP")
        assert out.app == "desktop_native"
        assert out.requires_approval is True
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_ollama_invalid_schema_raises_validation_error() -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        bad = {
            "app": "unknown_cloud_app",
            "action": "chat",
            "session_mode": "ephemeral",
            "requires_approval": False,
            "prompt": "test",
            "reason": "bad",
        }
        return httpx.Response(200, json={"response": json.dumps(bad)})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = IntentRouter(http_client=client)
    try:
        with pytest.raises(ValidationError):
            await router.route("test prompt")
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_prompt_verbatim_preservation_botname_prefix_and_ollama_model_filter() -> None:
    # 1. Exact prompt preserved even if LLM mutates text
    async def mutating_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "response": json.dumps(
                    {
                        "app": "local_ollama",
                        "action": "coding",
                        "session_mode": "ephemeral",
                        "requires_approval": False,
                        "prompt": "corrupted prompt",
                        "reason": "coding",
                    }
                )
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(mutating_handler))
    router = IntentRouter(http_client=client)
    try:
        d = await router.route("Refactor PORT=8080 without touching 127.0.0.1")
        assert d.prompt == "Refactor PORT=8080 without touching 127.0.0.1"
    finally:
        await client.aclose()

    # 2. @botname suffix + preferred_app=gemini_web image inference
    # A neutral bot handle: the test is about stripping "@botname", not about any one bot.
    d_bot = await router.route("/gemini@example_bot explain ARP")
    assert d_bot.app == "gemini_web" and d_bot.prompt == "explain ARP"
    d_img = await router.route("draw an image of a raccoon", preferred_app="gemini_web")
    assert d_img.action == "image_generation"

    # 3. Embedding models excluded when resolving Ollama model
    async def tags_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"models": [{"name": "nomic-embed-text:latest"}, {"name": "gemma4:12b"}]},
        )

    tclient = httpx.AsyncClient(transport=httpx.MockTransport(tags_handler))
    try:
        chosen = await resolve_ollama_model("http://127.0.0.1:11434", "missing:7b", http_client=tclient)
        assert chosen == "gemma4:12b"
    finally:
        await tclient.aclose()

"""Unit tests for circuit breaker, fallback routing, permission gates, and per-app locking."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app_wrapper.config import load_registry
from app_wrapper.drivers.base import BaseAppDriver, WrapperErrorCode, WrapperResult
from app_wrapper.router.dispatcher import FaradayDispatcher
from app_wrapper.router.intent_router import RouteDecision


class _StubDriver(BaseAppDriver):
    def __init__(self, app_name: str, outcomes: list[WrapperResult] | None = None, *, delay_s: float = 0.0, requires_approval: bool = False) -> None:
        self.app_name = app_name
        self.outcomes = list(outcomes or [WrapperResult(app=app_name, text=f"{app_name} ok")])
        self.delay_s = delay_s
        self.requires_approval = requires_approval
        self.calls: list[tuple[str, str, str]] = []
        self.active_now = 0
        self.max_concurrent = 0

    async def run(self, prompt: str, action: str = "chat", session_mode: str = "ephemeral") -> WrapperResult:
        self.calls.append((prompt, action, session_mode))
        self.active_now += 1
        self.max_concurrent = max(self.max_concurrent, self.active_now)
        try:
            if self.delay_s > 0:
                await asyncio.sleep(self.delay_s)
            if len(self.outcomes) > 1:
                return self.outcomes.pop(0)
            return self.outcomes[0]
        finally:
            self.active_now -= 1

    async def health_check(self) -> bool:
        return True


def _reg_with_desktop_enabled() -> dict[str, Any]:
    reg = load_registry()
    reg["apps"]["desktop_native"]["enabled"] = True
    return reg


@pytest.mark.asyncio
async def test_circuit_trips_after_three_transient_failures_and_falls_back_on_fourth() -> None:
    now = 100.0
    gemini = _StubDriver(
        "gemini_web",
        outcomes=[
            WrapperResult(app="gemini_web", error_code=WrapperErrorCode.TIMEOUT, error_message="t1"),
            WrapperResult(app="gemini_web", error_code=WrapperErrorCode.SELECTOR_ERROR, error_message="s2"),
            WrapperResult(app="gemini_web", error_code=WrapperErrorCode.TIMEOUT, error_message="t3"),
            WrapperResult(app="gemini_web", text="should not run while open"),
        ],
    )
    copilot = _StubDriver("copilot_web", outcomes=[WrapperResult(app="copilot_web", text="from copilot")])
    local = _StubDriver("local_ollama", outcomes=[WrapperResult(app="local_ollama", text="from local")])

    disp = FaradayDispatcher(
        registry=load_registry(),
        drivers={"gemini_web": gemini, "copilot_web": copilot, "local_ollama": local},
        permission_mode="Smart",
        clock=lambda: now,
    )

    for _ in range(3):
        res = await disp.dispatch("/gemini hello")
        assert res.error_code in (WrapperErrorCode.TIMEOUT, WrapperErrorCode.SELECTOR_ERROR)
        assert res.fallback_used is False

    states = disp.get_circuit_states()
    assert states["gemini_web"]["state"] == "open"
    assert states["gemini_web"]["failures"] == 3

    # 4th call bypasses open gemini_web and falls back to copilot_web
    res4 = await disp.dispatch("/gemini hello")
    assert res4.app == "copilot_web"
    assert res4.text == "from copilot"
    assert res4.fallback_used is True
    assert len(gemini.calls) == 3

    # After cooldown expires (300s), circuit closes cleanly
    now += 301.0
    res5 = await disp.dispatch("/gemini hello")
    assert res5.app == "gemini_web"
    assert res5.fallback_used is False
    assert disp.get_circuit_states()["gemini_web"]["state"] == "closed"


@pytest.mark.asyncio
async def test_auth_required_and_rate_limited_trip_immediately_and_chain_fallback() -> None:
    now = 50.0
    gemini = _StubDriver(
        "gemini_web",
        outcomes=[WrapperResult(app="gemini_web", error_code=WrapperErrorCode.AUTH_REQUIRED, error_message="login required")],
    )
    copilot = _StubDriver(
        "copilot_web",
        outcomes=[WrapperResult(app="copilot_web", error_code=WrapperErrorCode.RATE_LIMITED, error_message="429")],
    )
    local = _StubDriver(
        "local_ollama",
        outcomes=[WrapperResult(app="local_ollama", text="local rescue")],
    )
    disp = FaradayDispatcher(
        registry=load_registry(),
        drivers={"gemini_web": gemini, "copilot_web": copilot, "local_ollama": local},
        permission_mode="Smart",
        clock=lambda: now,
    )

    res = await disp.dispatch("/gemini summarize this")
    assert res.app == "local_ollama"
    assert res.text == "local rescue"
    assert res.fallback_used is True
    states = disp.get_circuit_states()
    assert states["gemini_web"]["state"] == "open"
    assert states["copilot_web"]["state"] == "open"

    # Manual reset restores gemini_web
    disp.reset_circuit("gemini_web")
    assert disp.get_circuit_states()["gemini_web"]["state"] == "closed"


@pytest.mark.asyncio
async def test_permission_modes_yolo_smart_and_manual() -> None:
    reg = _reg_with_desktop_enabled()
    gemini = _StubDriver("gemini_web")
    desktop = _StubDriver("desktop_native", requires_approval=True)
    local = _StubDriver("local_ollama")
    drivers = {"gemini_web": gemini, "desktop_native": desktop, "local_ollama": local}

    # Smart: web_cdp allowed unless requires_approval=True; desktop_native paused without approved=True
    smart = FaradayDispatcher(registry=reg, drivers=drivers, permission_mode="Smart")
    assert (await smart.dispatch("/gemini hi")).error_code == WrapperErrorCode.NONE

    sens_decision = RouteDecision(
        app="gemini_web",
        action="chat",
        requires_approval=True,
        prompt="read ~/.ssh key",
        reason="sensitive",
    )
    denied_sens = await smart.dispatch_decision(sens_decision, approved=False)
    assert denied_sens.error_code == WrapperErrorCode.PERMISSION_DENIED
    assert denied_sens.metadata["requires_approval"] is True

    denied_desktop = await smart.dispatch("open gimp", preferred_app="desktop_native", approved=False)
    assert denied_desktop.error_code == WrapperErrorCode.PERMISSION_DENIED
    assert (await smart.dispatch("open gimp", preferred_app="desktop_native", approved=True)).error_code == WrapperErrorCode.NONE

    # Manual: local_ollama allowed; web_cdp denied unless approved=True
    manual = FaradayDispatcher(registry=reg, drivers=drivers, permission_mode="Manual")
    assert (await manual.dispatch("/local fix script")).error_code == WrapperErrorCode.NONE
    assert (await manual.dispatch("/gemini hi")).error_code == WrapperErrorCode.PERMISSION_DENIED
    assert (await manual.dispatch("/gemini hi", approved=True)).error_code == WrapperErrorCode.NONE

    # YOLO: everything executes immediately without approved=True
    yolo = FaradayDispatcher(registry=reg, drivers=drivers, permission_mode="YOLO")
    assert (await yolo.dispatch_decision(sens_decision, approved=False)).error_code == WrapperErrorCode.NONE
    assert (await yolo.dispatch("open gimp", preferred_app="desktop_native")).error_code == WrapperErrorCode.NONE


@pytest.mark.asyncio
async def test_per_app_locking_serializes_same_app_while_allowing_cross_app_concurrency() -> None:
    gemini = _StubDriver("gemini_web", delay_s=0.06)
    copilot = _StubDriver("copilot_web", delay_s=0.06)
    disp = FaradayDispatcher(
        registry=load_registry(),
        drivers={"gemini_web": gemini, "copilot_web": copilot},
        permission_mode="YOLO",
    )

    events: list[str] = []

    async def trace(tag: str, cmd: str) -> WrapperResult:
        events.append(f"start:{tag}")
        out = await disp.dispatch(cmd)
        events.append(f"end:{tag}")
        return out

    # Two concurrent gemini calls must never overlap inside gemini.run
    await asyncio.gather(
        trace("g1", "/gemini one"),
        trace("g2", "/gemini two"),
        trace("c1", "/copilot three"),
    )
    assert gemini.max_concurrent == 1
    assert len(gemini.calls) == 2
    assert len(copilot.calls) == 1


@pytest.mark.asyncio
async def test_cdp_offline_skips_web_fallbacks_to_local_ollama_and_persists_circuit(tmp_path) -> None:
    import httpx
    from app_wrapper.drivers._web_common import is_rate_limited_text
    from app_wrapper.drivers.copilot_web import scrub_copilot_text
    from app_wrapper.drivers.gemini_web import scrub_gemini_text
    from app_wrapper.router.dispatcher import LocalOllamaDriver
    from app_wrapper.router.intent_router import IntentRouter

    gemini = _StubDriver(
        "gemini_web",
        outcomes=[WrapperResult(app="gemini_web", error_code=WrapperErrorCode.CDP_OFFLINE, error_message="offline")],
    )
    copilot = _StubDriver("copilot_web", outcomes=[WrapperResult(app="copilot_web", text="should be skipped")])
    local = _StubDriver("local_ollama", outcomes=[WrapperResult(app="local_ollama", text="local rescue")])
    state_file = tmp_path / "circuits.json"

    # Failing Ollama router also falls back cleanly to local_ollama instead of crashing dispatch()
    async def fail_router(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    rclient = httpx.AsyncClient(transport=httpx.MockTransport(fail_router))
    try:
        disp = FaradayDispatcher(
            registry=load_registry(),
            router=IntentRouter(http_client=rclient),
            drivers={"gemini_web": gemini, "copilot_web": copilot, "local_ollama": local},
            permission_mode="Smart",
            state_path=state_file,
        )
        # CDP_OFFLINE on gemini_web skips copilot_web (web_cdp) straight to local_ollama
        res = await disp.dispatch("/gemini hi")
        assert res.app == "local_ollama"
        assert res.fallback_used is True
        assert copilot.calls == []

        # Auto-route fallback when router fails HTTP 500
        auto_res = await disp.dispatch("summarize notes")
        assert auto_res.app == "local_ollama"
        assert auto_res.fallback_used is True
    finally:
        await rclient.aclose()

    # Circuit persistence across dispatcher instances + reset validation
    disp2 = FaradayDispatcher(registry=load_registry(), state_path=state_file)
    assert disp2.reset_circuit("nonexistent")["ok"] is False
    assert disp2.reset_circuit("gemini")["app"] == "gemini_web"

    # Empty Ollama response becomes WrapperErrorCode.UNKNOWN (not NONE)
    async def empty_ollama(_req: httpx.Request) -> httpx.Response:
        if _req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "gemma4:12b"}]})
        return httpx.Response(200, json={"response": ""})

    oclient = httpx.AsyncClient(transport=httpx.MockTransport(empty_ollama))
    try:
        odrv = LocalOllamaDriver(http_client=oclient)
        ores = await odrv.run("hi")
        assert ores.error_code == WrapperErrorCode.UNKNOWN
    finally:
        await oclient.aclose()

    # Text scrubbing + rate limit precision
    assert scrub_gemini_text("Gemini said\nEdit\nHello\nYou can also:\nCreate a reusable style from this image") == "Hello"
    assert scrub_copilot_text("Copilot said\nHi there\nGood response") == "Hi there"
    long_explain = ("HTTP 429 means rate limit handling is needed when " * 10).strip()
    assert is_rate_limited_text(long_explain) is False
    assert is_rate_limited_text("Too many requests. Please try again later.") is True

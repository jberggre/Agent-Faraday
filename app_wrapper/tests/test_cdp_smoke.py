"""Live smoke tests against dedicated loopback Chrome CDP at 127.0.0.1:9222."""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app_wrapper.drivers.base import WrapperErrorCode
from app_wrapper.drivers.cdp_session import CDPSessionManager, get_cdp_manager
from app_wrapper.router.dispatcher import FaradayDispatcher

_CDP_URL = "http://127.0.0.1:9222"


@pytest.mark.asyncio
async def test_cdp_endpoint_responds() -> None:
    cdp = get_cdp_manager(_CDP_URL)
    async with cdp.use_session() as alive:
        if not alive:
            pytest.skip("Chrome CDP endpoint unavailable at 127.0.0.1:9222")

        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(f"{_CDP_URL}/json/version")
        assert resp.status_code == 200
        data = resp.json()
        assert "Browser" in data
        assert "webSocketDebuggerUrl" in data
        assert "127.0.0.1" in data["webSocketDebuggerUrl"] or "localhost" in data["webSocketDebuggerUrl"]
    assert not await cdp.is_chrome_alive()


@pytest.mark.asyncio
async def test_gemini_chat_smoke() -> None:
    cdp = CDPSessionManager(_CDP_URL)
    dispatcher = FaradayDispatcher(cdp_manager=cdp, permission_mode="Smart")
    result = await dispatcher.dispatch("/gemini Reply with the single word: OK", preferred_app="gemini_web")
    if result.error_code == WrapperErrorCode.CDP_OFFLINE:
        pytest.skip("Chrome CDP endpoint unavailable at 127.0.0.1:9222")
    # Inspect primary driver directly if circuit tripped on AUTH_REQUIRED and fell back
    gemini_circuit = dispatcher.get_circuit_states().get("gemini_web", {})
    if gemini_circuit.get("last_error_code") == WrapperErrorCode.AUTH_REQUIRED.value or (
        result.error_code == WrapperErrorCode.AUTH_REQUIRED
    ):
        pytest.skip("Dedicated Chrome profile requires manual Google login (AUTH_REQUIRED)")

    assert result.error_code == WrapperErrorCode.NONE
    assert "ok" in result.text.lower()
    assert not await cdp.is_chrome_alive()


@pytest.mark.asyncio
async def test_gemini_image_smoke() -> None:
    cdp = CDPSessionManager(_CDP_URL)
    dispatcher = FaradayDispatcher(cdp_manager=cdp, permission_mode="Smart")
    result = await dispatcher.dispatch(
        "/img A minimalist neon cactus icon on a dark background",
        preferred_app="gemini_web",
    )
    if result.error_code == WrapperErrorCode.CDP_OFFLINE:
        pytest.skip("Chrome CDP endpoint unavailable at 127.0.0.1:9222")
    gemini_circuit = dispatcher.get_circuit_states().get("gemini_web", {})
    if gemini_circuit.get("last_error_code") == WrapperErrorCode.AUTH_REQUIRED.value or (
        result.error_code == WrapperErrorCode.AUTH_REQUIRED
    ):
        pytest.skip("Dedicated Chrome profile requires manual Google login (AUTH_REQUIRED)")

    assert result.error_code == WrapperErrorCode.NONE
    pngs = [Path(p) for p in result.artifacts if Path(p).suffix == ".png" and Path(p).is_file()]
    assert len(pngs) >= 1
    assert not await cdp.is_chrome_alive()

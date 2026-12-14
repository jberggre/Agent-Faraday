"""Live smoke tests against dedicated loopback Chrome CDP at 127.0.0.1:9222.

Chrome here can be a service of the operator's that this test is a guest in, so the
assertions ask whether Faraday closed the Chrome it launched, not whether the port is
quiet: an earlier assert made every run red on a machine that keeps Chrome for its
dashboard and Telegram gateway.
"""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app_wrapper.drivers.base import WrapperErrorCode
from app_wrapper.drivers.cdp_session import CDPSessionManager, get_cdp_manager
from app_wrapper.router.dispatcher import FaradayDispatcher

_CDP_URL = "http://127.0.0.1:9222"


async def _closed_its_own_chrome(cdp: CDPSessionManager) -> bool:
    """True when this manager did not leave a Chrome of its own behind."""
    return cdp._managed_proc is None or not await cdp.is_chrome_alive()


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
    assert await _closed_its_own_chrome(cdp)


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
    assert await _closed_its_own_chrome(cdp)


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
    assert await _closed_its_own_chrome(cdp)

"""Hardened Copilot Web driver operating over loopback Chrome CDP."""
from __future__ import annotations

import asyncio
import time

from playwright.async_api import Page

from app_wrapper.drivers._web_common import (
    check_auth_or_challenge,
    find_visible_locator,
    is_rate_limited_text,
    type_multiline_and_submit,
    wait_for_stable_response,
)
from app_wrapper.drivers.base import BaseAppDriver, WrapperErrorCode, WrapperResult
from app_wrapper.drivers.cdp_session import CDPSessionManager, get_cdp_manager

_AUTH_MARKERS = ("login.microsoftonline.com", "login.live.com", "/oauth2/")
_EDITOR_SELECTORS = (
    "textarea#userInput",
    "div[role='textbox']",
    "textarea[placeholder*='Message' i]",
)
_RESPONSE_SELECTORS = (
    "[data-content='ai-message']",
    "[data-testid='bot-response']",
    ".ac-textBlock",
)
_STOP_SELECTORS = (
    "button[aria-label*='Stop' i]",
    "button[data-testid='stop-button']",
)
_NEW_CHAT_SELECTORS = (
    "button[aria-label*='New chat' i]",
    "button[aria-label*='New topic' i]",
)


class CopilotWebDriver(BaseAppDriver):
    """Drives copilot.microsoft.com inside the user's logged-in Chrome CDP profile."""

    def __init__(
        self,
        *,
        cdp_manager: CDPSessionManager | None = None,
        url_match: str = "copilot.com",
        launch_url: str = "https://copilot.microsoft.com",
    ) -> None:
        self.cdp = cdp_manager or get_cdp_manager()
        self.url_match = "copilot.com" if url_match == "copilot.microsoft.com" else url_match
        self.launch_url = launch_url

    async def health_check(self) -> bool:
        return await self.cdp.is_chrome_alive()

    async def _prepare_thread(self, page: Page, session_mode: str) -> None:
        if session_mode != "ephemeral":
            return
        new_btn = await find_visible_locator(page, _NEW_CHAT_SELECTORS, timeout_ms=1500)
        if new_btn is not None:
            try:
                await new_btn.click()
                await asyncio.sleep(0.4)
                return
            except Exception:  # noqa: BLE001, S110 - fall back to direct navigation
                pass
        await page.goto(self.launch_url, wait_until="domcontentloaded", timeout=30_000)

    async def run(
        self,
        prompt: str,
        action: str = "quick_search",
        session_mode: str = "ephemeral",
    ) -> WrapperResult:
        t0 = time.monotonic()
        try:
            async with self.cdp.use_session() as alive:
                if not alive:
                    return WrapperResult(
                        app="copilot_web",
                        error_code=WrapperErrorCode.CDP_OFFLINE,
                        error_message=f"Chrome CDP offline at {self.cdp.cdp_url}",
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                    )

                page = await self.cdp.get_or_open_tab(self.url_match, self.launch_url)

                auth_err = await check_auth_or_challenge(page, app_key="copilot_web", auth_url_markers=_AUTH_MARKERS)
                if auth_err is not None:
                    return auth_err.model_copy(update={"elapsed_ms": int((time.monotonic() - t0) * 1000)})

                await self._prepare_thread(page, session_mode)
                auth_err = await check_auth_or_challenge(page, app_key="copilot_web", auth_url_markers=_AUTH_MARKERS)
                if auth_err is not None:
                    return auth_err.model_copy(update={"elapsed_ms": int((time.monotonic() - t0) * 1000)})

                editor = await find_visible_locator(page, _EDITOR_SELECTORS, timeout_ms=10_000)
                if editor is None:
                    return WrapperResult(
                        app="copilot_web",
                        error_code=WrapperErrorCode.SELECTOR_ERROR,
                        error_message=f"Could not find Copilot prompt input editor on {page.url}",
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                    )

                initial_count = 0
                for sel in _RESPONSE_SELECTORS:
                    cnt = await page.locator(sel).count()
                    if cnt > 0:
                        initial_count = cnt
                        break

                await type_multiline_and_submit(page, editor, prompt)

                timeout_s = 90.0 if action == "image_generation" else 45.0
                text, _latest, timed_out = await wait_for_stable_response(
                    page,
                    response_selectors=_RESPONSE_SELECTORS,
                    stop_selectors=_STOP_SELECTORS,
                    initial_count=initial_count,
                    timeout_s=timeout_s,
                    stability_s=1.5,
                )

                if text and is_rate_limited_text(text):
                    return WrapperResult(
                        app="copilot_web",
                        text=text,
                        error_code=WrapperErrorCode.RATE_LIMITED,
                        error_message="Copilot rate limit detected in response.",
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                    )

                if timed_out and not text:
                    return WrapperResult(
                        app="copilot_web",
                        error_code=WrapperErrorCode.TIMEOUT,
                        error_message=f"Timed out waiting for Copilot response after {int(timeout_s)}s.",
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                    )

                return WrapperResult(
                    app="copilot_web",
                    text=text,
                    error_code=WrapperErrorCode.NONE,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                    metadata={"url": page.url, "action": action},
                )
        except Exception as exc:  # noqa: BLE001 - map unexpected Playwright failures cleanly
            return WrapperResult(
                app="copilot_web",
                error_code=WrapperErrorCode.UNKNOWN,
                error_message=f"Copilot CDP driver error: {exc}",
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )

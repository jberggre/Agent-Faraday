"""Hardened Gemini Web driver operating over loopback Chrome CDP."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

from playwright.async_api import Locator, Page

from app_wrapper.drivers._web_common import (
    check_auth_or_challenge,
    find_visible_locator,
    is_rate_limited_text,
    type_multiline_and_submit,
    wait_for_stable_response,
)
from app_wrapper.drivers.base import BaseAppDriver, WrapperErrorCode, WrapperResult
from app_wrapper.drivers.cdp_session import CDPSessionManager, get_cdp_manager

_AUTH_MARKERS = ("accounts.google.com", "consent.google.com", "/signin", "ServiceLogin")
_EDITOR_SELECTORS = (
    "rich-textarea div[contenteditable='true']",
    "div[role='textbox']",
    "textarea[aria-label*='prompt' i]",
)
_RESPONSE_SELECTORS = (
    "model-response",
    "message-content",
    "[data-test-id='model-response']",
)
_STOP_SELECTORS = (
    "button[aria-label*='Stop' i]",
    "button:has-text('Stop generating')",
    "button:has-text('Stop response')",
)
_IMAGE_AUTH_PHRASES = (
    "signed out",
    "sign in",
    "log in",
    "need to sign in",
)
_ARTIFACTS_DIR = Path(__file__).resolve().parents[1] / "artifacts"


class GeminiWebDriver(BaseAppDriver):
    """Drives gemini.google.com inside the user's logged-in Chrome CDP profile."""

    def __init__(
        self,
        *,
        cdp_manager: CDPSessionManager | None = None,
        url_match: str = "gemini.google.com",
        launch_url: str = "https://gemini.google.com/app",
        artifacts_dir: Path | None = None,
    ) -> None:
        self.cdp = cdp_manager or get_cdp_manager()
        self.url_match = url_match
        self.launch_url = launch_url
        self.artifacts_dir = artifacts_dir or _ARTIFACTS_DIR

    async def health_check(self) -> bool:
        return await self.cdp.is_chrome_alive()

    async def _prepare_thread(self, page: Page, session_mode: str) -> None:
        if session_mode != "ephemeral":
            return
        # Direct navigation starts a clean thread without triggering the guest "Clear current chat?" modal.
        await page.goto(self.launch_url, wait_until="domcontentloaded", timeout=30_000)
        await asyncio.sleep(0.5)

    async def _capture_images(self, page: Page, latest_loc: Locator | None) -> list[str]:
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        root = latest_loc if latest_loc is not None else page.locator("body")
        imgs = root.locator("img")
        count = await imgs.count()
        saved: list[str] = []
        stamp = int(time.time() * 1000)
        idx = 0
        for i in range(count):
            img = imgs.nth(i)
            try:
                src = str((await img.get_attribute("src")) or "")
                if not any(tok in src for tok in ("googleusercontent", "blob:", "data:")):
                    continue
                box = await img.bounding_box()
                if not box or box.get("width", 0) < 64 or box.get("height", 0) < 64:
                    continue
                idx += 1
                out_path = self.artifacts_dir / f"gemini_{stamp}_{idx}.png"
                await img.screenshot(path=str(out_path))
                saved.append(str(out_path))
            except Exception:  # noqa: BLE001, S112 - skip detached/icon images cleanly
                continue
        return saved

    async def run(
        self,
        prompt: str,
        action: str = "chat",
        session_mode: str = "ephemeral",
    ) -> WrapperResult:
        t0 = time.monotonic()
        try:
            async with self.cdp.use_session() as alive:
                if not alive:
                    return WrapperResult(
                        app="gemini_web",
                        error_code=WrapperErrorCode.CDP_OFFLINE,
                        error_message=f"Chrome CDP offline at {self.cdp.cdp_url}",
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                    )

                page = await self.cdp.get_or_open_tab(self.url_match, self.launch_url)

                auth_err = await check_auth_or_challenge(page, app_key="gemini_web", auth_url_markers=_AUTH_MARKERS)
                if auth_err is not None:
                    return auth_err.model_copy(update={"elapsed_ms": int((time.monotonic() - t0) * 1000)})

                await self._prepare_thread(page, session_mode)
                auth_err = await check_auth_or_challenge(page, app_key="gemini_web", auth_url_markers=_AUTH_MARKERS)
                if auth_err is not None:
                    return auth_err.model_copy(update={"elapsed_ms": int((time.monotonic() - t0) * 1000)})

                editor = await find_visible_locator(page, _EDITOR_SELECTORS, timeout_ms=10_000)
                if editor is None:
                    return WrapperResult(
                        app="gemini_web",
                        error_code=WrapperErrorCode.SELECTOR_ERROR,
                        error_message=f"Could not find Gemini prompt input editor on {page.url}",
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
                text, latest_loc, timed_out = await wait_for_stable_response(
                    page,
                    response_selectors=_RESPONSE_SELECTORS,
                    stop_selectors=_STOP_SELECTORS,
                    initial_count=initial_count,
                    timeout_s=timeout_s,
                    stability_s=1.5,
                )

                if text and is_rate_limited_text(text):
                    return WrapperResult(
                        app="gemini_web",
                        text=text,
                        error_code=WrapperErrorCode.RATE_LIMITED,
                        error_message="Gemini rate limit detected in response.",
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                    )

                artifacts: list[str] = []
                if action == "image_generation":
                    # Allow image render elements a brief moment after text settles
                    await asyncio.sleep(0.5)
                    artifacts = await self._capture_images(page, latest_loc)
                    if not artifacts and text and any(p in text.lower() for p in _IMAGE_AUTH_PHRASES):
                        return WrapperResult(
                            app="gemini_web",
                            text=text,
                            error_code=WrapperErrorCode.AUTH_REQUIRED,
                            error_message="Gemini requires Google sign-in for image generation.",
                            elapsed_ms=int((time.monotonic() - t0) * 1000),
                            metadata={"url": page.url, "action": action},
                        )

                if timed_out and not text and not artifacts:
                    return WrapperResult(
                        app="gemini_web",
                        error_code=WrapperErrorCode.TIMEOUT,
                        error_message=f"Timed out waiting for Gemini response after {int(timeout_s)}s.",
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                    )

                return WrapperResult(
                    app="gemini_web",
                    text=text,
                    artifacts=artifacts,
                    error_code=WrapperErrorCode.NONE,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                    metadata={"url": page.url, "action": action},
                )
        except Exception as exc:  # noqa: BLE001 - map unexpected Playwright failures cleanly
            return WrapperResult(
                app="gemini_web",
                error_code=WrapperErrorCode.UNKNOWN,
                error_message=f"Gemini CDP driver error: {exc}",
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )

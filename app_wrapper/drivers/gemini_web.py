"""Hardened Gemini Web driver operating over loopback Chrome CDP."""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

from playwright.async_api import Page

from app_wrapper.drivers._web_common import (
    capture_generated_images,
    check_auth_or_challenge,
    default_artifacts_dir,
    find_visible_locator,
    is_rate_limited_text,
    snapshot_response_counts,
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
_INNER_TEXT_SELECTORS = (
    "message-content .markdown",
    ".model-response-text",
    "message-content",
)
_STOP_SELECTORS = (
    "button[aria-label*='Stop' i]",
    "button:has-text('Stop generating')",
    "button:has-text('Stop response')",
)
_IMAGE_AUTH_PHRASES = (
    "you might be signed out",
    "you're signed out",
    "signed out",
    "sign in to create",
    "sign in to generate",
    "please sign in",
    "need to sign in",
)
_IMAGE_VERB_PREFIX_RE = re.compile(
    r"^\s*(?:please\s+)?(?:generate|create|make|draw|paint|sketch|render|design)\b",
    re.IGNORECASE,
)
_TRAILING_CHROME_LINES = frozenset(
    {
        "you can also:",
        "create a reusable style from this image",
        "export to sheets",
        "modify response",
        "double-check response",
        "share & export",
        "good response",
        "bad response",
        "listen",
        "copy",
        "more",
    }
)


def scrub_gemini_text(raw: str) -> str:
    """Strip Gemini UI chrome headers and footer action suggestions."""
    lines = [ln.rstrip() for ln in str(raw or "").replace("\r\n", "\n").splitlines()]
    while lines and lines[0].strip().lower() in ("", "gemini said", "edit", "show thinking"):
        lines.pop(0)
    while lines and lines[-1].strip().lower() in _TRAILING_CHROME_LINES:
        lines.pop()
    return "\n".join(lines).strip()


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
        self.artifacts_dir = artifacts_dir or default_artifacts_dir()

    async def health_check(self) -> bool:
        if await self.cdp.is_chrome_alive():
            return True
        return bool(self.cdp.auto_launch and self.cdp._build_launch_command() is not None)

    async def _prepare_thread(self, page: Page, session_mode: str, *, created_new: bool) -> None:
        if session_mode != "ephemeral" or created_new:
            return
        # Direct navigation starts a clean thread without triggering the guest "Clear current chat?" modal.
        await page.goto(self.launch_url, wait_until="domcontentloaded", timeout=30_000)
        await asyncio.sleep(0.5)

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
                    detail = f" ({self.cdp._last_launch_error})" if getattr(self.cdp, "_last_launch_error", "") else ""
                    return WrapperResult(
                        app="gemini_web",
                        error_code=WrapperErrorCode.CDP_OFFLINE,
                        error_message=f"Chrome CDP offline at {self.cdp.cdp_url}{detail}",
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                    )

                page, created_new = await self.cdp.get_or_open_tab_with_status(self.url_match, self.launch_url)

                auth_err = await check_auth_or_challenge(page, app_key="gemini_web", auth_url_markers=_AUTH_MARKERS)
                if auth_err is not None:
                    return auth_err.model_copy(update={"elapsed_ms": int((time.monotonic() - t0) * 1000)})

                await self._prepare_thread(page, session_mode, created_new=created_new)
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

                initial_counts = await snapshot_response_counts(page, _RESPONSE_SELECTORS)
                send_prompt = str(prompt or "").strip()
                if action == "image_generation" and send_prompt and not _IMAGE_VERB_PREFIX_RE.match(send_prompt):
                    send_prompt = f"Generate an image of: {send_prompt}"

                await type_multiline_and_submit(
                    page,
                    editor,
                    send_prompt,
                    clear_first=(session_mode == "sticky"),
                )

                timeout_s = 90.0 if action == "image_generation" else 45.0
                text, latest_loc, timed_out, mid_auth = await wait_for_stable_response(
                    page,
                    response_selectors=_RESPONSE_SELECTORS,
                    stop_selectors=_STOP_SELECTORS,
                    initial_counts=initial_counts,
                    timeout_s=timeout_s,
                    stability_s=1.5,
                    inner_text_selectors=_INNER_TEXT_SELECTORS,
                    scrub_fn=scrub_gemini_text,
                    app_key="gemini_web",
                    auth_url_markers=_AUTH_MARKERS,
                    require_non_empty=(action != "image_generation"),
                )
                if mid_auth is not None:
                    return mid_auth.model_copy(update={"elapsed_ms": int((time.monotonic() - t0) * 1000)})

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
                    artifacts = await capture_generated_images(
                        page,
                        latest_loc,
                        artifacts_dir=self.artifacts_dir,
                        prefix="gemini",
                        wait_s=25.0,
                    )
                    if not artifacts and text and len(text) < 350 and any(p in text.lower() for p in _IMAGE_AUTH_PHRASES):
                        return WrapperResult(
                            app="gemini_web",
                            text=text,
                            error_code=WrapperErrorCode.AUTH_REQUIRED,
                            error_message="Gemini requires Google sign-in for image generation.",
                            elapsed_ms=int((time.monotonic() - t0) * 1000),
                            metadata={"url": page.url, "action": action},
                        )
                    if not artifacts and timed_out:
                        return WrapperResult(
                            app="gemini_web",
                            text=text,
                            error_code=WrapperErrorCode.TIMEOUT,
                            error_message="Timed out waiting for Gemini to finish rendering generated image(s).",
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

                if not text and not artifacts:
                    return WrapperResult(
                        app="gemini_web",
                        error_code=WrapperErrorCode.SELECTOR_ERROR,
                        error_message="Gemini returned an empty response container.",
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

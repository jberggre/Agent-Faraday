"""Hardened Copilot Web driver operating over loopback Chrome CDP."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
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

_AUTH_MARKERS = ("login.microsoftonline.com", "login.live.com", "account.microsoft.com", "/oauth2/")
_EDITOR_SELECTORS = (
    "textarea#userInput",
    "div[role='textbox']",
    "textarea[placeholder*='Message' i]",
)
_RESPONSE_SELECTORS = (
    "[data-content='ai-message']",
    "[data-testid='bot-response']",
    "article",
)
_STOP_SELECTORS = (
    "button[aria-label*='Stop' i]",
    "button[data-testid='stop-button']",
)
_NEW_CHAT_SELECTORS = (
    "button[aria-label*='New chat' i]",
    "button[aria-label*='New topic' i]",
)
_COPILOT_CHROME_LINES = frozenset({"copilot said", "copilot", "copy", "good response", "bad response", "like", "dislike"})


def scrub_copilot_text(raw: str) -> str:
    """Strip Copilot UI chrome headers and footer feedback labels."""
    lines = [ln.rstrip() for ln in str(raw or "").replace("\r\n", "\n").splitlines()]
    while lines and lines[0].strip().lower() in ("", "copilot said", "copilot"):
        lines.pop(0)
    while lines and lines[-1].strip().lower() in _COPILOT_CHROME_LINES:
        lines.pop()
    return "\n".join(lines).strip()


class CopilotWebDriver(BaseAppDriver):
    """Drives copilot.microsoft.com / copilot.com inside the user's logged-in Chrome CDP profile."""

    def __init__(
        self,
        *,
        cdp_manager: CDPSessionManager | None = None,
        url_match: str | Sequence[str] = ("copilot.microsoft.com", "copilot.com"),
        launch_url: str = "https://copilot.microsoft.com",
        artifacts_dir: Path | None = None,
    ) -> None:
        self.cdp = cdp_manager or get_cdp_manager()
        if isinstance(url_match, str):
            self.url_match: tuple[str, ...] = (
                ("copilot.microsoft.com", "copilot.com")
                if url_match in ("copilot.microsoft.com", "copilot.com", "")
                else (url_match,)
            )
        else:
            self.url_match = tuple(url_match)
        self.launch_url = launch_url
        self.artifacts_dir = artifacts_dir or default_artifacts_dir()

    async def health_check(self) -> bool:
        if await self.cdp.is_chrome_alive():
            return True
        return bool(self.cdp.auto_launch and self.cdp._build_launch_command() is not None)

    async def _prepare_thread(self, page: Page, session_mode: str, *, created_new: bool) -> None:
        if session_mode != "ephemeral" or created_new:
            return
        new_btn = await find_visible_locator(page, _NEW_CHAT_SELECTORS, timeout_ms=1500)
        if new_btn is not None:
            try:
                old_url = page.url
                await new_btn.click()
                for _ in range(10):
                    counts = await snapshot_response_counts(page, _RESPONSE_SELECTORS)
                    if page.url != old_url or sum(counts.values()) == 0:
                        return
                    await asyncio.sleep(0.2)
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
                    detail = f" ({self.cdp._last_launch_error})" if getattr(self.cdp, "_last_launch_error", "") else ""
                    return WrapperResult(
                        app="copilot_web",
                        error_code=WrapperErrorCode.CDP_OFFLINE,
                        error_message=f"Chrome CDP offline at {self.cdp.cdp_url}{detail}",
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                    )

                page, created_new = await self.cdp.get_or_open_tab_with_status(self.url_match, self.launch_url)

                auth_err = await check_auth_or_challenge(page, app_key="copilot_web", auth_url_markers=_AUTH_MARKERS)
                if auth_err is not None:
                    return auth_err.model_copy(update={"elapsed_ms": int((time.monotonic() - t0) * 1000)})

                await self._prepare_thread(page, session_mode, created_new=created_new)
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

                initial_counts = await snapshot_response_counts(page, _RESPONSE_SELECTORS)
                await type_multiline_and_submit(
                    page,
                    editor,
                    prompt,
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
                    scrub_fn=scrub_copilot_text,
                    app_key="copilot_web",
                    auth_url_markers=_AUTH_MARKERS,
                    require_non_empty=(action != "image_generation"),
                )
                if mid_auth is not None:
                    return mid_auth.model_copy(update={"elapsed_ms": int((time.monotonic() - t0) * 1000)})

                if text and is_rate_limited_text(text):
                    return WrapperResult(
                        app="copilot_web",
                        text=text,
                        error_code=WrapperErrorCode.RATE_LIMITED,
                        error_message="Copilot rate limit detected in response.",
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                    )

                artifacts: list[str] = []
                if action == "image_generation":
                    artifacts = await capture_generated_images(
                        page,
                        latest_loc,
                        artifacts_dir=self.artifacts_dir,
                        prefix="copilot",
                        wait_s=20.0,
                    )

                if timed_out and not text and not artifacts:
                    return WrapperResult(
                        app="copilot_web",
                        error_code=WrapperErrorCode.TIMEOUT,
                        error_message=f"Timed out waiting for Copilot response after {int(timeout_s)}s.",
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                    )

                if not text and not artifacts:
                    return WrapperResult(
                        app="copilot_web",
                        error_code=WrapperErrorCode.SELECTOR_ERROR,
                        error_message="Copilot returned an empty response container.",
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                    )

                return WrapperResult(
                    app="copilot_web",
                    text=text,
                    artifacts=artifacts,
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

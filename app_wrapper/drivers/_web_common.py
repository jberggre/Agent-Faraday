"""Shared Playwright helpers for web CDP drivers (auth guards, multiline input, stability)."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence

from playwright.async_api import Locator, Page

from app_wrapper.drivers.base import WrapperErrorCode, WrapperResult

_RATE_LIMIT_PHRASES = (
    "too many requests",
    "rate limit",
    "try again later",
    "you've reached your",
    "you have reached your",
    "quota exceeded",
)

_CAPTCHA_SELECTORS = (
    "iframe[src*='recaptcha']",
    "iframe[src*='turnstile']",
    "iframe[src*='challenges.cloudflare.com']",
    "input[type='password']",
)


async def check_auth_or_challenge(
    page: Page,
    *,
    app_key: str,
    auth_url_markers: Sequence[str],
) -> WrapperResult | None:
    """Return AUTH_REQUIRED immediately if URL or page shows login, consent, or CAPTCHA."""
    current_url = (page.url or "").lower()
    for marker in auth_url_markers:
        if marker.lower() in current_url:
            return WrapperResult(
                app=app_key,
                error_code=WrapperErrorCode.AUTH_REQUIRED,
                error_message=f"Manual sign-in or consent required at {page.url}",
                metadata={"url": page.url},
            )

    for selector in _CAPTCHA_SELECTORS:
        try:
            loc = page.locator(selector).first
            if await loc.count() > 0 and await loc.is_visible():
                return WrapperResult(
                    app=app_key,
                    error_code=WrapperErrorCode.AUTH_REQUIRED,
                    error_message=f"Authentication or anti-bot challenge detected on {page.url}",
                    metadata={"url": page.url},
                )
        except Exception:  # noqa: BLE001, S112 - best-effort DOM check
            continue

    try:
        challenge_text = page.get_by_text("Verify you are human", exact=False).first
        if await challenge_text.count() > 0 and await challenge_text.is_visible():
            return WrapperResult(
                app=app_key,
                error_code=WrapperErrorCode.AUTH_REQUIRED,
                error_message=f"Human verification prompt requires user action on {page.url}",
                metadata={"url": page.url},
            )
    except Exception:  # noqa: BLE001, S110 - best-effort DOM check
        pass

    return None


async def find_visible_locator(page: Page, selectors: Sequence[str], *, timeout_ms: int = 8000) -> Locator | None:
    """Wait briefly for the first matching visible selector in *selectors*."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible():
                    return loc
            except Exception:  # noqa: BLE001, S112 - ignore transient detachment while loading
                continue
        await asyncio.sleep(0.2)
    return None


async def type_multiline_and_submit(page: Page, editor: Locator, prompt: str) -> None:
    """Focus *editor*, insert multiline text safely via Shift+Enter, and press Enter."""
    await editor.click()
    lines = prompt.replace("\r\n", "\n").split("\n")
    for idx, line in enumerate(lines):
        if line:
            await page.keyboard.insert_text(line)
        if idx < len(lines) - 1:
            await page.keyboard.press("Shift+Enter")
    await asyncio.sleep(0.1)
    await page.keyboard.press("Enter")


async def _any_visible(page: Page, selectors: Sequence[str]) -> bool:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if await loc.count() > 0 and await loc.is_visible():
                return True
        except Exception:  # noqa: BLE001, S112 - ignore detached nodes
            continue
    return False


async def _latest_response(page: Page, response_selectors: Sequence[str]) -> tuple[int, str, Locator | None]:
    for sel in response_selectors:
        try:
            loc = page.locator(sel)
            cnt = await loc.count()
            if cnt > 0:
                last = loc.nth(cnt - 1)
                txt = (await last.inner_text()).strip()
                return cnt, txt, last
        except Exception:  # noqa: BLE001, S112 - ignore transient DOM replacement
            continue
    return 0, "", None


async def wait_for_stable_response(
    page: Page,
    *,
    response_selectors: Sequence[str],
    stop_selectors: Sequence[str],
    initial_count: int,
    timeout_s: float,
    stability_s: float = 1.5,
) -> tuple[str, Locator | None, bool]:
    """Wait for a new response container, stop-button disappearance, and 1.5s text stability."""
    deadline = time.monotonic() + timeout_s
    last_text = ""
    last_change = time.monotonic()
    saw_new = False
    latest_loc: Locator | None = None

    while time.monotonic() < deadline:
        cnt, current_text, loc = await _latest_response(page, response_selectors)
        if cnt > initial_count:
            saw_new = True
            latest_loc = loc
        elif cnt > 0 and cnt == initial_count and current_text and not saw_new:
            latest_loc = loc

        if current_text != last_text:
            last_text = current_text
            last_change = time.monotonic()

        stopping = await _any_visible(page, stop_selectors)
        if saw_new and not stopping and (time.monotonic() - last_change) >= stability_s:
            # Return once we have non-empty text OR waited >= 2s in case response is image-only
            if last_text or (time.monotonic() - last_change) >= 2.0:
                return last_text, latest_loc, False

        await asyncio.sleep(0.3)

    return last_text, latest_loc, True


def is_rate_limited_text(text: str) -> bool:
    """Return True if *text* indicates an upstream provider rate limit."""
    lowered = text.lower()
    return any(phrase in lowered for phrase in _RATE_LIMIT_PHRASES)

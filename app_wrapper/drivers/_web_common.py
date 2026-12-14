"""Shared Playwright helpers for web CDP drivers (auth guards, multiline input, stability, scrubbing)."""
from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from playwright.async_api import Locator, Page

from app_wrapper.drivers.base import WrapperErrorCode, WrapperResult

_RATE_LIMIT_PHRASES = (
    "too many requests",
    "rate limit exceeded",
    "try again later",
    "you've reached your",
    "you have reached your",
    "quota exceeded",
)

_CAPTCHA_SELECTORS = (
    "iframe[src*='recaptcha']",
    "iframe[src*='turnstile']",
    "iframe[src*='challenges.cloudflare.com']",
    ".cf-turnstile",
    ".g-recaptcha",
    "input[type='password']",
)

_CHALLENGE_PHRASES = (
    "Verify you are human",
    "Before you continue to Google",
    "Just a moment...",
    "Sign in to continue",
)

_SEND_BUTTON_SELECTORS = (
    "button[aria-label*='Send' i]",
    "button[data-testid*='send' i]",
    "button[type='submit']",
)

_PLACEHOLDER_LINES = frozenset(
    {
        "",
        "gemini said",
        "copilot said",
        "edit",
        "show thinking",
        "thinking...",
        "thinking",
        "creating your image...",
        "just a sec...",
        "loading...",
    }
)


def default_artifacts_dir() -> Path:
    """Store generated image artifacts under FARADAY_DATA_DIR when set, else app_wrapper/artifacts."""
    data_dir = os.environ.get("FARADAY_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir) / "artifacts"
    return Path(__file__).resolve().parents[1] / "artifacts"


def prune_old_artifacts(artifacts_dir: Path, *, max_age_s: float = 86_400.0) -> None:
    """Remove generated .png files older than *max_age_s* without touching .gitkeep."""
    if not artifacts_dir.is_dir():
        return
    cutoff = time.time() - max_age_s
    for item in artifacts_dir.glob("*.png"):
        try:
            if item.is_file() and item.stat().st_mtime < cutoff:
                item.unlink(missing_ok=True)
        except OSError:
            continue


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

    for phrase in _CHALLENGE_PHRASES:
        try:
            loc = page.get_by_text(phrase, exact=False).first
            if await loc.count() > 0 and await loc.is_visible():
                return WrapperResult(
                    app=app_key,
                    error_code=WrapperErrorCode.AUTH_REQUIRED,
                    error_message=f"Human verification or sign-in prompt detected on {page.url}",
                    metadata={"url": page.url},
                )
        except Exception:  # noqa: BLE001, S112 - best-effort DOM check
            continue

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


async def type_multiline_and_submit(
    page: Page,
    editor: Locator,
    prompt: str,
    *,
    clear_first: bool = False,
) -> None:
    """Focus *editor*, optionally clear old draft, insert multiline text via Shift+Enter, and submit."""
    await editor.click()
    if clear_first:
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Backspace")
    lines = prompt.replace("\r\n", "\n").split("\n")
    for idx, line in enumerate(lines):
        if line:
            await page.keyboard.insert_text(line)
        if idx < len(lines) - 1:
            await page.keyboard.press("Shift+Enter")
    await asyncio.sleep(0.2)
    await page.keyboard.press("Enter")
    await asyncio.sleep(0.4)

    # Fallback: if Enter inserted a newline instead of submitting, click visible Send button.
    try:
        current = (await editor.inner_text()).strip()
        first_line = next((ln.strip() for ln in lines if ln.strip()), "")
        if first_line and len(first_line) >= 4 and first_line[:24] in current:
            btn = await find_visible_locator(page, _SEND_BUTTON_SELECTORS, timeout_ms=800)
            if btn is not None:
                await btn.click()
    except Exception:  # noqa: BLE001, S110 - Enter already submitted if editor detached
        pass


async def _any_visible(page: Page, selectors: Sequence[str]) -> bool:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if await loc.count() > 0 and await loc.is_visible():
                return True
        except Exception:  # noqa: BLE001, S112 - ignore detached nodes
            continue
    return False


async def snapshot_response_counts(page: Page, response_selectors: Sequence[str]) -> dict[str, int]:
    """Capture per-selector baseline response counts before prompt submission."""
    counts: dict[str, int] = {}
    for sel in response_selectors:
        try:
            counts[sel] = await page.locator(sel).count()
        except Exception:  # noqa: BLE001 - treat inaccessible selector as 0
            counts[sel] = 0
    return counts


async def _latest_response(
    page: Page,
    response_selectors: Sequence[str],
    initial_counts: dict[str, int],
    *,
    inner_text_selectors: Sequence[str] = (),
) -> tuple[bool, str, Locator | None]:
    for sel in response_selectors:
        try:
            loc = page.locator(sel)
            cnt = await loc.count()
            if cnt > 0:
                last = loc.nth(cnt - 1)
                saw_new = cnt > initial_counts.get(sel, 0)
                text_node = last
                for inner_sel in inner_text_selectors:
                    inner = last.locator(inner_sel).last
                    if await inner.count() > 0:
                        text_node = inner
                        break
                txt = (await text_node.inner_text()).strip()
                if saw_new or last is not None:
                    return saw_new, txt, last
        except Exception:  # noqa: BLE001, S112 - ignore transient DOM replacement
            continue
    return False, "", None


def _is_meaningful_text(text: str, *, scrub_fn: Callable[[str], str] | None = None) -> bool:
    cleaned = scrub_fn(text) if scrub_fn is not None else text
    lines = [ln.strip().lower() for ln in cleaned.splitlines() if ln.strip()]
    return any(ln not in _PLACEHOLDER_LINES for ln in lines)


async def wait_for_stable_response(
    page: Page,
    *,
    response_selectors: Sequence[str],
    stop_selectors: Sequence[str],
    initial_counts: dict[str, int] | int,
    timeout_s: float,
    stability_s: float = 1.5,
    inner_text_selectors: Sequence[str] = (),
    scrub_fn: Callable[[str], str] | None = None,
    app_key: str = "",
    auth_url_markers: Sequence[str] = (),
    require_non_empty: bool = True,
) -> tuple[str, Locator | None, bool, WrapperResult | None]:
    """Wait for a new response container, stop-button disappearance, and 1.5s text stability."""
    if isinstance(initial_counts, int):
        counts = {sel: initial_counts for sel in response_selectors}
    else:
        counts = dict(initial_counts)

    deadline = time.monotonic() + timeout_s
    last_text = ""
    last_change = time.monotonic()
    latest_loc: Locator | None = None
    last_auth_check = time.monotonic()

    while time.monotonic() < deadline:
        saw_new, raw_text, loc = await _latest_response(
            page,
            response_selectors,
            counts,
            inner_text_selectors=inner_text_selectors,
        )
        if loc is not None:
            latest_loc = loc
        current_text = scrub_fn(raw_text) if (scrub_fn is not None and raw_text) else raw_text

        if current_text != last_text:
            last_text = current_text
            last_change = time.monotonic()

        stopping = await _any_visible(page, stop_selectors)
        meaningful = _is_meaningful_text(last_text)
        if saw_new and not stopping and (time.monotonic() - last_change) >= stability_s:
            if meaningful or not require_non_empty:
                return last_text, latest_loc, False, None

        if auth_url_markers and app_key and (time.monotonic() - last_auth_check) >= 2.0:
            last_auth_check = time.monotonic()
            auth_err = await check_auth_or_challenge(
                page,
                app_key=app_key,
                auth_url_markers=auth_url_markers,
            )
            if auth_err is not None:
                return last_text, latest_loc, False, auth_err

        await asyncio.sleep(0.3)

    return last_text, latest_loc, True, None


_DECODED_JS = "(el, floor) => Boolean(el.complete && el.naturalWidth >= floor && el.naturalHeight >= floor)"


async def _is_decoded(img: Locator, floor: int) -> bool:
    """True when *img* has finished decoding at least *floor* pixels square.

    Playwright rejects `arguments` inside `evaluate`, so passing the floor as an
    argument raised and every image was treated as not ready: Gemini's finished
    picture sat on screen while the caller reported a timeout.
    """
    try:
        return bool(await img.evaluate(_DECODED_JS, floor))
    except Exception:  # noqa: BLE001 - a detached <img> cannot answer and is not ready
        return False


async def capture_generated_images(
    page: Page,
    latest_loc: Locator | None,
    *,
    artifacts_dir: Path,
    prefix: str = "img",
    wait_s: float = 12.0,
    min_dim: int = 150,
    min_natural: int = 256,
) -> list[str]:
    """Poll *latest_loc* for fully-decoded generated images and save PNG screenshots."""
    if latest_loc is None:
        return []
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    prune_old_artifacts(artifacts_dir)

    deadline = time.monotonic() + max(0.5, wait_s)
    while time.monotonic() < deadline:
        imgs = latest_loc.locator("img")
        count = await imgs.count()
        candidates: list[Locator] = []
        for i in range(count):
            img = imgs.nth(i)
            try:
                src = str((await img.get_attribute("src")) or "")
                alt = str((await img.get_attribute("alt")) or "").lower()
                if "avatar" in alt or "profile" in alt:
                    continue
                if not any(tok in src for tok in ("googleusercontent", "blob:", "data:", "oaiusercontent", "bing")):
                    continue
                if not await _is_decoded(img, min_natural):
                    continue
                box = await img.bounding_box()
                if not box or box.get("width", 0) < min_dim or box.get("height", 0) < min_dim:
                    continue
                candidates.append(img)
            except Exception:  # noqa: BLE001, S112 - ignore transient image reload
                continue

        if candidates:
            await asyncio.sleep(0.4)
            saved: list[str] = []
            stamp = int(time.time() * 1000)
            for idx, img in enumerate(candidates, start=1):
                try:
                    out_path = artifacts_dir / f"{prefix}_{stamp}_{idx}.png"
                    await img.screenshot(path=str(out_path))
                    if out_path.is_file() and out_path.stat().st_size > 0:
                        saved.append(str(out_path))
                except Exception:  # noqa: BLE001, S112 - skip detached image
                    continue
            if saved:
                return saved
        await asyncio.sleep(0.4)

    del page
    return []


def is_rate_limited_text(text: str) -> bool:
    """Return True if a short provider error reply indicates an upstream rate limit."""
    cleaned = str(text or "").strip()
    if not cleaned or len(cleaned) >= 350:
        return False
    lowered = cleaned.lower()
    return any(re.search(rf"\b{re.escape(phrase)}\b", lowered) for phrase in _RATE_LIMIT_PHRASES)

"""Singleton Playwright CDP connection manager with per-app asyncio locks."""
from __future__ import annotations

import asyncio
import inspect
from typing import Any
from urllib.parse import urlparse

import httpx
from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _validate_loopback_cdp_url(cdp_url: str) -> str:
    cleaned = str(cdp_url or "").strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in _LOOPBACK_HOSTS:
        raise ValueError(f"CDP endpoint must bind strictly to loopback (got {cdp_url!r})")
    return cleaned


class CDPSessionManager:
    """Manages a persistent loopback Chrome CDP connection without closing the browser."""

    def __init__(self, cdp_url: str = "http://127.0.0.1:9222") -> None:
        self.cdp_url = _validate_loopback_cdp_url(cdp_url)
        self._connect_lock = asyncio.Lock()
        self._app_locks: dict[str, asyncio.Lock] = {}
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None

    def get_app_lock(self, app_key: str) -> asyncio.Lock:
        """Return a dedicated asyncio.Lock per app so different apps can run concurrently."""
        lock = self._app_locks.get(app_key)
        if lock is None:
            lock = asyncio.Lock()
            self._app_locks[app_key] = lock
        return lock

    async def is_chrome_alive(self) -> bool:
        """Probe /json/version on loopback Chrome with a 2-second timeout."""
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(f"{self.cdp_url}/json/version")
            return resp.status_code == 200
        except Exception:  # noqa: BLE001 - liveness probe returns bool rather than raising
            return False

    async def connect(self) -> Browser:
        """Attach to the already-running Chrome instance over CDP (never launches or closes it)."""
        async with self._connect_lock:
            if self._browser is not None and self._browser.is_connected():
                return self._browser
            if self._playwright is None:
                self._playwright = await async_playwright().start()

            connect_fn = self._playwright.chromium.connect_over_cdp
            extra_kwargs: dict[str, Any] = {}
            try:
                params = inspect.signature(connect_fn).parameters
                if "is_local" in params:
                    extra_kwargs["is_local"] = True
                if "no_defaults" in params:
                    extra_kwargs["no_defaults"] = True
            except (TypeError, ValueError):
                extra_kwargs = {}

            try:
                self._browser = await connect_fn(self.cdp_url, **extra_kwargs)
            except TypeError:
                self._browser = await connect_fn(self.cdp_url)
            return self._browser

    async def get_or_open_tab(self, url_match: str, launch_url: str) -> Page:
        """Reuse the existing persistent context[0] and matching tab, or open one in the background."""
        browser = await self.connect()
        try:
            contexts = browser.contexts
            context: BrowserContext = contexts[0] if contexts else await browser.new_context()
            pages = list(context.pages)
        except Exception:  # noqa: BLE001 - stale CDP handle recovers via clean reconnect
            self._browser = None
            browser = await self.connect()
            contexts = browser.contexts
            context = contexts[0] if contexts else await browser.new_context()
            pages = list(context.pages)

        needle = url_match.lower().strip()
        for page in pages:
            if page.is_closed():
                continue
            if needle and needle in (page.url or "").lower():
                return page

        page = await context.new_page()
        await page.goto(launch_url, wait_until="domcontentloaded", timeout=30_000)
        return page


_MANAGER_SINGLETON: CDPSessionManager | None = None


def get_cdp_manager(cdp_url: str = "http://127.0.0.1:9222") -> CDPSessionManager:
    """Return the process-wide CDPSessionManager singleton."""
    global _MANAGER_SINGLETON
    validated = _validate_loopback_cdp_url(cdp_url)
    if _MANAGER_SINGLETON is None or _MANAGER_SINGLETON.cdp_url != validated:
        _MANAGER_SINGLETON = CDPSessionManager(validated)
    return _MANAGER_SINGLETON


def reset_singleton() -> None:
    """Reset the module singleton (for isolated unit tests)."""
    global _MANAGER_SINGLETON
    _MANAGER_SINGLETON = None

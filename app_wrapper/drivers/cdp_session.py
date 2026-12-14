"""Singleton Playwright CDP connection manager with per-app locks and on-demand Chrome lifecycle."""
from __future__ import annotations

import asyncio
import atexit
import contextlib
import inspect
import os
import shutil
import signal
import subprocess
import time
import weakref
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from app_wrapper.config import load_registry

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_LIVE_MANAGERS: weakref.WeakSet[CDPSessionManager] = weakref.WeakSet()


def _validate_loopback_cdp_url(cdp_url: str) -> str:
    cleaned = str(cdp_url or "").strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in _LOOPBACK_HOSTS:
        raise ValueError(f"CDP endpoint must bind strictly to loopback (got {cdp_url!r})")
    return cleaned


def _terminate_process_group(proc: subprocess.Popen[bytes], *, grace_s: float = 4.0) -> None:
    """Terminate *proc* and its process group gracefully, falling back to SIGKILL."""
    if proc.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGTERM)
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.1)
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        proc.wait(timeout=2.0)


@atexit.register
def _cleanup_live_managers() -> None:
    for mgr in list(_LIVE_MANAGERS):
        proc = getattr(mgr, "_managed_proc", None)
        if proc is not None and proc.poll() is None:
            _terminate_process_group(proc, grace_s=1.0)
            mgr._managed_proc = None


class CDPSessionManager:
    """Manages a loopback Chrome CDP session with optional on-demand launch and auto-close."""

    def __init__(
        self,
        cdp_url: str = "http://127.0.0.1:9222",
        *,
        auto_launch: bool = True,
        headless: bool = True,
        close_when_done: bool = True,
        chrome_binary: str = "/usr/bin/google-chrome",
        profile_dir: str | Path = "~/.config/faraday-chrome-profile",
    ) -> None:
        self.cdp_url = _validate_loopback_cdp_url(cdp_url)
        self.auto_launch = bool(auto_launch)
        self.headless = bool(headless)
        self.close_when_done = bool(close_when_done)
        self.chrome_binary = str(chrome_binary or "/usr/bin/google-chrome")
        self.profile_dir = str(profile_dir or "~/.config/faraday-chrome-profile")

        self._loop: asyncio.AbstractEventLoop | None = None
        self._connect_lock: asyncio.Lock | None = None
        self._app_locks: dict[str, asyncio.Lock] = {}
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._managed_proc: subprocess.Popen[bytes] | None = None
        self._active_users: int = 0
        self._last_launch_error: str = ""
        _LIVE_MANAGERS.add(self)

    def _ensure_loop_locks(self) -> asyncio.Lock:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not None and self._loop is not None and self._loop is not running:
            # New event loop: reset loop-bound primitives safely.
            self._connect_lock = None
            self._app_locks = {}
            self._browser = None
            self._playwright = None
        if running is not None:
            self._loop = running
        if self._connect_lock is None:
            self._connect_lock = asyncio.Lock()
        return self._connect_lock

    def get_app_lock(self, app_key: str) -> asyncio.Lock:
        """Return a dedicated asyncio.Lock per app so different apps can run concurrently."""
        self._ensure_loop_locks()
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
            if resp.status_code != 200:
                return False
            data = resp.json()
            return isinstance(data, dict) and bool(data.get("webSocketDebuggerUrl"))
        except Exception:  # noqa: BLE001 - liveness probe returns bool rather than raising
            return False

    def _build_launch_command(self) -> list[str] | None:
        binary = shutil.which(self.chrome_binary) or (
            self.chrome_binary if Path(self.chrome_binary).is_file() else None
        )
        if not binary:
            return None
        parsed = urlparse(self.cdp_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 9222
        profile_path = Path(self.profile_dir).expanduser()
        profile_path.mkdir(parents=True, exist_ok=True, mode=0o700)
        with contextlib.suppress(OSError):
            os.chmod(profile_path, 0o700)
        cmd = [
            str(binary),
            f"--remote-debugging-port={port}",
            f"--remote-debugging-address={host}",
            f"--user-data-dir={profile_path}",
            "--no-first-run",
            "--no-default-browser-check",
            "--no-restore-session-state",
        ]
        if self.headless:
            cmd.append("--headless=new")
        return cmd

    async def _ensure_chrome_running(self) -> bool:
        """Start managed Chrome on loopback CDP if offline and auto_launch is enabled."""
        if self._managed_proc is not None and self._managed_proc.poll() is not None:
            self._managed_proc = None
        if await self.is_chrome_alive():
            return True
        if not self.auto_launch:
            return False
        cmd = self._build_launch_command()
        if cmd is None:
            self._last_launch_error = f"Chrome binary not found: {self.chrome_binary}"
            return False

        self._last_launch_error = ""
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                err_tail = ""
                stderr_stream = getattr(proc, "stderr", None)
                if stderr_stream is not None:
                    with contextlib.suppress(OSError, ValueError):
                        err_tail = stderr_stream.read(1024).decode("utf-8", errors="replace").strip()
                    with contextlib.suppress(OSError, ValueError):
                        stderr_stream.close()
                self._last_launch_error = err_tail or f"Chrome exited early (code {proc.returncode})"
                return False
            if await self.is_chrome_alive():
                stderr_stream = getattr(proc, "stderr", None)
                if stderr_stream is not None:
                    with contextlib.suppress(OSError, ValueError):
                        stderr_stream.close()
                self._managed_proc = proc
                return True
            await asyncio.sleep(0.25)

        stderr_stream = getattr(proc, "stderr", None)
        if stderr_stream is not None:
            with contextlib.suppress(OSError, ValueError):
                stderr_stream.close()
        await asyncio.to_thread(_terminate_process_group, proc, grace_s=2.0)
        self._last_launch_error = "Timed out waiting for Chrome CDP endpoint"
        return False

    async def _stop_playwright_client(self) -> None:
        self._browser = None
        pw = self._playwright
        self._playwright = None
        if pw is not None:
            with contextlib.suppress(Exception):
                await pw.stop()

    async def _stop_managed_chrome(self) -> None:
        """Terminate only the Chrome subprocess spawned by this manager when idle."""
        if self._managed_proc is None or self._active_users > 0:
            return
        proc = self._managed_proc
        # Stop Playwright driver cleanly (never calls browser.close()) before stopping managed Chrome.
        await self._stop_playwright_client()
        try:
            if proc.poll() is not None:
                return
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(proc.pid, signal.SIGTERM)
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    return
                await asyncio.sleep(0.1)
        finally:
            if proc.poll() is None:
                with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await asyncio.to_thread(proc.wait, 2.0)
            self._managed_proc = None

    async def aclose(self) -> None:
        """Cleanly close the Playwright client and terminate any managed Chrome process."""
        lock = self._ensure_loop_locks()
        async with lock:
            await self._stop_playwright_client()
            if self._managed_proc is not None:
                proc = self._managed_proc
                self._managed_proc = None
                await asyncio.to_thread(_terminate_process_group, proc, grace_s=2.0)

    @contextlib.asynccontextmanager
    async def use_session(self) -> AsyncIterator[bool]:
        """Ensure Chrome CDP is available for the block, closing managed Chrome once idle."""
        lock = self._ensure_loop_locks()
        async with lock:
            self._active_users += 1
            try:
                alive = await self._ensure_chrome_running()
            except Exception:
                self._active_users = max(0, self._active_users - 1)
                raise
        try:
            yield alive
        finally:
            async with lock:
                self._active_users = max(0, self._active_users - 1)
                if self._active_users == 0 and self.close_when_done and self._managed_proc is not None:
                    await self._stop_managed_chrome()

    async def _connect_unlocked(self) -> Browser:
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

    async def connect(self) -> Browser:
        """Attach to the running Chrome instance over CDP (never launches or closes external Chrome)."""
        lock = self._ensure_loop_locks()
        async with lock:
            return await self._connect_unlocked()

    @staticmethod
    def _page_matches(url: str, needles: tuple[str, ...]) -> bool:
        if not needles:
            return False
        raw = (url or "").lower()
        host = (urlparse(raw).hostname or "").lower()
        return any(n and (n in host or n in raw) for n in needles)

    async def get_or_open_tab_with_status(
        self, url_match: str | Sequence[str], launch_url: str
    ) -> tuple[Page, bool]:
        """Reuse context[0] and matching tab, returning `(page, created_new)`."""
        needles = (
            (url_match.lower().strip(),)
            if isinstance(url_match, str)
            else tuple(str(m).lower().strip() for m in url_match if str(m).strip())
        )
        lock = self._ensure_loop_locks()
        async with lock:
            browser = await self._connect_unlocked()
            try:
                contexts = browser.contexts
                context: BrowserContext = contexts[0] if contexts else await browser.new_context()
                pages = list(context.pages)
            except Exception:  # noqa: BLE001 - stale CDP handle recovers via clean reconnect under lock
                self._browser = None
                browser = await self._connect_unlocked()
                contexts = browser.contexts
                context = contexts[0] if contexts else await browser.new_context()
                pages = list(context.pages)

        for page in pages:
            if page.is_closed():
                continue
            if self._page_matches(page.url or "", needles):
                return page, False

        page = await context.new_page()
        try:
            await page.goto(launch_url, wait_until="domcontentloaded", timeout=30_000)
        except Exception:
            with contextlib.suppress(Exception):
                await page.close()
            raise
        return page, True

    async def get_or_open_tab(self, url_match: str | Sequence[str], launch_url: str) -> Page:
        """Reuse the existing persistent context[0] and matching tab, or open one in the background."""
        page, _created = await self.get_or_open_tab_with_status(url_match, launch_url)
        return page


_MANAGER_SINGLETON: CDPSessionManager | None = None


def get_cdp_manager(
    cdp_url: str | None = None,
    *,
    registry: dict[str, Any] | None = None,
) -> CDPSessionManager:
    """Return the process-wide CDPSessionManager singleton configured from *registry*."""
    global _MANAGER_SINGLETON
    reg = registry
    if reg is None:
        try:
            reg = load_registry()
        except Exception:  # noqa: BLE001 - fall back to safe defaults if registry missing
            reg = {}
    resolved_url = cdp_url or str(reg.get("cdp_endpoint") or "http://127.0.0.1:9222")
    validated = _validate_loopback_cdp_url(resolved_url)
    auto_launch = bool(reg.get("cdp_auto_launch", True))
    headless = bool(reg.get("cdp_headless", True))
    close_when_done = bool(reg.get("cdp_close_when_done", True))
    chrome_binary = str(reg.get("chrome_binary") or "/usr/bin/google-chrome")
    profile_dir = str(reg.get("chrome_profile_dir") or "~/.config/faraday-chrome-profile")

    if _MANAGER_SINGLETON is not None and (
        _MANAGER_SINGLETON.cdp_url != validated
        or _MANAGER_SINGLETON.auto_launch != auto_launch
        or _MANAGER_SINGLETON.headless != headless
        or _MANAGER_SINGLETON.close_when_done != close_when_done
        or _MANAGER_SINGLETON.chrome_binary != chrome_binary
        or _MANAGER_SINGLETON.profile_dir != profile_dir
    ):
        old_proc = _MANAGER_SINGLETON._managed_proc
        if old_proc is not None and old_proc.poll() is None:
            _terminate_process_group(old_proc, grace_s=1.0)
            _MANAGER_SINGLETON._managed_proc = None
        _MANAGER_SINGLETON = None

    if _MANAGER_SINGLETON is None:
        _MANAGER_SINGLETON = CDPSessionManager(
            validated,
            auto_launch=auto_launch,
            headless=headless,
            close_when_done=close_when_done,
            chrome_binary=chrome_binary,
            profile_dir=profile_dir,
        )
    return _MANAGER_SINGLETON


def reset_singleton() -> None:
    """Reset the module singleton (for isolated unit tests)."""
    global _MANAGER_SINGLETON
    if _MANAGER_SINGLETON is not None:
        old_proc = _MANAGER_SINGLETON._managed_proc
        if old_proc is not None and old_proc.poll() is None:
            _terminate_process_group(old_proc, grace_s=1.0)
            _MANAGER_SINGLETON._managed_proc = None
    _MANAGER_SINGLETON = None

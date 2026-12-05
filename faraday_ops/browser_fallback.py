"""Sandboxed browser fallback — stops and pings blocked on login, captcha, or payment walls.

Plan D11: when a sandboxed headless Chromium fetch encounters a wall (captcha,
payment checkout, or credential/login), detect it immediately, never submit forms
or credentials, record a needs_owner item, and send a proactive "blocked" ping.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any


WALL_KINDS = ("login", "captcha", "payment")

# ------------------------------------------------------------------ wall detection

_CAPTCHA_PATTERNS = [
    re.compile(r"recaptcha", re.IGNORECASE),
    re.compile(r"hcaptcha", re.IGNORECASE),
    re.compile(r"turnstile", re.IGNORECASE),
    re.compile(r"verify you are human", re.IGNORECASE),
    re.compile(r"are you a robot", re.IGNORECASE),
    re.compile(r"captcha", re.IGNORECASE),
    re.compile(r"cloudflare challenge", re.IGNORECASE),
    re.compile(r"just a moment\.\.\.", re.IGNORECASE),
    re.compile(r"bot check", re.IGNORECASE),
]

_PAYMENT_PATTERNS = [
    re.compile(r"card number", re.IGNORECASE),
    re.compile(r"credit card", re.IGNORECASE),
    re.compile(r"\bcvv\b", re.IGNORECASE),
    re.compile(r"\bcvc\b", re.IGNORECASE),
    re.compile(r"billing address", re.IGNORECASE),
    re.compile(r"checkout", re.IGNORECASE),
    re.compile(r"pay now", re.IGNORECASE),
    re.compile(r"complete purchase", re.IGNORECASE),
    re.compile(r"payment method", re.IGNORECASE),
]

_LOGIN_PATTERNS = [
    re.compile(r'type=["\']password["\']'),
    re.compile(r"type=\'password\'"),
    re.compile(r"sign in", re.IGNORECASE),
    re.compile(r"log in", re.IGNORECASE),
    re.compile(r"/login", re.IGNORECASE),
    re.compile(r"/signin", re.IGNORECASE),
    re.compile(r"enter your password", re.IGNORECASE),
    re.compile(r"two-factor", re.IGNORECASE),
    re.compile(r"\b2fa\b", re.IGNORECASE),
]


def detect_wall(
    *, url: str = "", title: str = "", html: str = "", text: str = ""
) -> tuple[str, str]:
    """Detect login / captcha / payment walls in a fetched page.

    Returns ``(wall_kind, reason)`` or ``("", "")`` when no wall is found.

    Captcha / anti-bot is checked first so it always wins over login/payment.
    """
    # Normalise inputs once.
    url_lower = url.lower()
    title_lower = title.lower()
    html_lower = html.lower()
    text_lower = text.lower()
    combined = f"{url_lower} {title_lower} {html_lower} {text_lower}"

    # 1. Captcha / anti-bot (checked first).
    for pat in _CAPTCHA_PATTERNS:
        if pat.search(combined):
            return ("captcha", "Captcha or anti-bot verification detected; Faraday never solves captchas.")

    # 2. Payment / checkout wall.
    for pat in _PAYMENT_PATTERNS:
        if pat.search(combined):
            return ("payment", "Payment or checkout wall detected; Faraday never enters payment details.")

    # 3. Login / credential wall.
    for pat in _LOGIN_PATTERNS:
        if pat.search(combined):
            return ("login", "Login or credential wall detected; Faraday never enters credentials.")

    return ("", "")


# ------------------------------------------------------------------ browser fallback runner

def run_browser_fallback(
    cfg: dict[str, Any],
    *,
    url: str,
    task_title: str = "",
    fetcher=None,
    now: datetime | None = None,
    notifier=None,
    push_callback=None,
) -> dict[str, Any]:
    """Run the sandboxed browser fallback for *url*.

    Returns a result dict with keys ``ok``, ``blocked``, ``wall``, and optionally
    ``title``, ``text``, ``url``, ``needs_owner_id``.
    """
    # --- enabled check ---------------------------------------------------
    bf_cfg = cfg.get("browser_fallback") or {}
    if not bf_cfg.get("enabled", False):
        return {
            "ok": False,
            "blocked": True,
            "wall": "disabled",
            "reason": "Browser fallback is off by default (browser_fallback.enabled is false).",
        }

    # --- URL validation --------------------------------------------------
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"browser_fallback only supports http/https URLs, got {url!r}")

    moment = now or datetime.now(UTC)

    # --- fetch ------------------------------------------------------------
    if fetcher is not None:
        result = fetcher(url)
    else:
        # Attempt Playwright headless Chromium.
        try:
            from playwright.sync_api import sync_playwright  # type: ignore[import-untyped]
        except ImportError:
            return {
                "ok": False,
                "blocked": True,
                "wall": "playwright_unavailable",
                "reason": "Playwright is not installed; cannot run sandboxed browser.",
            }

        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True)
                page = browser.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                html = page.content()
                title = page.title()
                text = page.inner_text("body") if page.body() else ""
                url_actual = page.url
                browser.close()
            result = {"url": url_actual, "title": title, "html": html, "text": text}
        except Exception:  # noqa: BLE001 — Playwright errors are treated as blocked
            return {
                "ok": False,
                "blocked": True,
                "wall": "browser_error",
                "reason": "Sandboxed browser failed to load the page.",
            }

    # --- wall detection ---------------------------------------------------
    wall, reason = detect_wall(
        url=result.get("url", ""),
        title=result.get("title", ""),
        html=result.get("html", ""),
        text=result.get("text", ""),
    )

    if wall:
        # IMMEDIATELY stop — never submit forms / credentials / captchas.
        from . import needs_owner
        from .proactive_pings import send_proactive_ping

        title_label = task_title or url
        kind = f"browser_{wall}"
        rec = needs_owner.record(
            cfg,
            kind=kind,
            title=f"Browser blocked ({wall}): {title_label}",
            detail=reason,
        )
        send_proactive_ping(
            "blocked",
            title=title_label,
            detail=reason,
            cfg=cfg,
            now=moment,
            notifier=notifier,
            push_callback=push_callback,
        )

        item_id = rec.get("item", {}).get("id", "")
        return {
            "ok": False,
            "blocked": True,
            "wall": wall,
            "reason": reason,
            "needs_owner_id": item_id,
        }

    # --- clean page — success ---------------------------------------------
    return {
        "ok": True,
        "blocked": False,
        "wall": "",
        "title": result.get("title", ""),
        "text": result.get("text", ""),
        "url": result.get("url", url),
    }

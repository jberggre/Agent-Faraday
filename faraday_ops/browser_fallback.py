"""Sandboxed browser fallback — stops and pings blocked on login, captcha, or payment walls.

Plan D11: when a sandboxed headless Chromium fetch encounters a wall (captcha,
payment checkout, or credential/login), detect it immediately, never submit forms
or credentials, record a needs_owner item, and send a proactive "blocked" ping.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import urllib.parse
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from typing import Any


WALL_KINDS = ("login", "captcha", "payment")

# ------------------------------------------------------------------ URL safety

def _is_forbidden_host(host: str) -> bool:
    """Return True when *host* resolves to a forbidden (loopback/private/etc.) address."""
    # Imported here: the workbench package imports notify, which imports this module.
    from faraday_ops.workbench.egress_rules import _is_public_ip

    try:
        addr = ip_address(host)
    except ValueError:
        return False
    return not _is_public_ip(addr)


def _is_safe_url(url: str) -> bool:
    """Validate that *url* does not target loopback, private, link-local or CGNAT."""
    if not url.startswith(("http://", "https://")):
        return False
    parsed = urllib.parse.urlparse(url)
    hostname = parsed.hostname
    if hostname is None:
        return False
    if _is_forbidden_host(hostname):
        return False
    try:
        import socket

        infos = socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_STREAM)
        for info in infos:
            resolved_ip = info[4][0]
            if _is_forbidden_host(resolved_ip):
                return False
    except (socket.gaierror, OSError):
        pass
    return True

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

# Structural evidence required for login detection (to avoid false positives
# from nav links, marketing copy, etc.).
_LOGIN_STRUCTURAL = [
    # A password input field.
    re.compile(r'type=["\']password["\']', re.IGNORECASE),
]

# Structural evidence required for payment detection.
_PAYMENT_STRUCTURAL = [
    # Card-number or credit-card input fields (by name or autocomplete).
    re.compile(r'name=["\'](?:card|cc|credit_card|card_number)["\']', re.IGNORECASE),
    re.compile(r'autocomplete=["\']cc-[a-z]+["\']', re.IGNORECASE),
    re.compile(r'autocomplete=["\']cc-number["\']', re.IGNORECASE),
]


def detect_wall(
    *, url: str = "", title: str = "", html: str = "", text: str = ""
) -> tuple[str, str]:
    """Detect login / captcha / payment walls in a fetched page.

    Returns ``(wall_kind, reason)`` or ``("", "")`` when no wall is found.

    Captcha / anti-bot is checked first so it always wins over login/payment.

    Login and payment detection require structural evidence (e.g. a password input
    inside a <form>, a card-number field) to avoid false positives from nav links,
    marketing copy, or plain text mentions.
    """
    # Normalise inputs once.
    url_lower = url.lower()
    title_lower = title.lower()
    html_lower = html.lower()
    text_lower = text.lower()

    # ------------------------------------------------------------------
    # 1. Captcha / anti-bot — keyword-only (specific service names).
    # ------------------------------------------------------------------
    combined_for_captcha = f"{url_lower} {title_lower} {html_lower} {text_lower}"
    for pat in _CAPTCHA_PATTERNS:
        if pat.search(combined_for_captcha):
            return (
                "captcha",
                "Captcha or anti-bot verification detected; Faraday never solves captchas.",
            )

    # ------------------------------------------------------------------
    # 2. Payment / checkout wall — require structural evidence in HTML.
    # ------------------------------------------------------------------
    payment_structural_hit = any(
        pat.search(html_lower) for pat in _PAYMENT_STRUCTURAL
    )
    if payment_structural_hit:
        return (
            "payment",
            "Payment or checkout wall detected; Faraday never enters payment details.",
        )

    # Fallback: keyword match on title/URL only (not body text) for payment.
    payment_title_url = f"{url_lower} {title_lower}"
    for pat in _PAYMENT_PATTERNS:
        if pat.search(payment_title_url):
            return (
                "payment",
                "Payment or checkout wall detected; Faraday never enters payment details.",
            )

    # ------------------------------------------------------------------
    # 3. Login / credential wall — require structural evidence in HTML.
    # ------------------------------------------------------------------
    login_structural_hit = any(
        pat.search(html_lower) for pat in _LOGIN_STRUCTURAL
    )
    if login_structural_hit:
        return (
            "login",
            "Login or credential wall detected; Faraday never enters credentials.",
        )

    # Fallback: keyword match on title/URL only (not body text) for login.
    login_title_url = f"{url_lower} {title_lower}"
    for pat in _LOGIN_PATTERNS:
        if pat.search(login_title_url):
            return (
                "login",
                "Login or credential wall detected; Faraday never enters credentials.",
            )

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

    # Refuse loopback, private, link-local and CGNAT targets.
    if not _is_safe_url(url):
        return {
            "ok": False,
            "blocked": True,
            "wall": "unsafe_url",
            "reason": f"Refused to fetch {url}: target is loopback/private/link-local/CGNAT.",
        }

    moment = now or datetime.now(UTC)

    # --- fetch ------------------------------------------------------------
    if fetcher is not None:
        try:
            result = fetcher(url)
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "blocked": True,
                "wall": "browser_error",
                "reason": f"{type(exc).__name__}: {exc}",
            }
    else:
        if sys.platform == "darwin":
            return {
                "ok": False,
                "blocked": True,
                "wall": "sandbox_unavailable",
                "reason": "The sandboxed browser does not run on macOS yet.",
            }
        # Attempt Playwright headless Chromium inside bubblewrap sandbox.
        if shutil.which("bwrap") is None:
            return {
                "ok": False,
                "blocked": True,
                "wall": "sandbox_unavailable",
                "reason": "bubblewrap is not installed; cannot run sandboxed browser.",
            }

        workspace = Path.cwd()
        from faraday_ops.workbench.sandbox import wrap

        sandbox_argv = wrap(
            [sys.executable, "-m", "faraday_ops.browser_runner", url],
            workspace=workspace,
            mode="workspace-write",
            network=True,
            proxy=None,
        )

        try:
            proc_result = subprocess.run(sandbox_argv, capture_output=True, text=True, timeout=60)
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "blocked": True,
                "wall": "browser_error",
                "reason": f"{type(exc).__name__}: {exc}",
            }

        if proc_result.returncode != 0 or not proc_result.stdout.strip():
            return {
                "ok": False,
                "blocked": True,
                "wall": "browser_error",
                "reason": f"Sandboxed browser failed: {proc_result.stderr.strip() or 'no output'}",
            }

        try:
            data = json.loads(proc_result.stdout)
        except json.JSONDecodeError:
            return {
                "ok": False,
                "blocked": True,
                "wall": "browser_error",
                "reason": "Sandboxed browser produced invalid JSON.",
            }

        if not data.get("sandboxed"):
            return {
                "ok": False,
                "blocked": True,
                "wall": "browser_error",
                "reason": "Sandboxed browser did not report sandboxed=true.",
            }

        result = {"url": data.get("url", url), "title": data.get("title", ""), "html": data.get("html", ""), "text": data.get("text", "")}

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

"""D11: Sandboxed browser fallback — stops and pings blocked on login, captcha, or payment walls."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from faraday_ops import needs_owner
from tests.conftest import repo_config_file
from faraday_ops.browser_fallback import detect_wall, run_browser_fallback
from faraday_ops.workbench.settings import FIELDS


class _SpyNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


def test_detect_wall_catches_captcha_payment_and_login_and_allows_normal_pages():
    wall, reason = detect_wall(title="Just a moment...", html='<div class="g-recaptcha">Verify you are human</div>')
    assert wall == "captcha"
    assert "captcha" in reason.lower()

    wall2, reason2 = detect_wall(url="https://vendor.example.com/checkout", text="Enter your card number and CVV to pay now")
    assert wall2 == "payment"
    assert "payment" in reason2.lower()

    wall3, reason3 = detect_wall(url="https://portal.example.com/login", html='<form><input type="password" name="pw"></form>')
    assert wall3 == "login"
    assert "credential" in reason3.lower() or "login" in reason3.lower()

    assert detect_wall(url="https://docs.example.com/guide", title="API Guide", text="Public documentation") == ("", "")


def test_browser_fallback_off_by_default_and_pings_blocked_on_walls(tmp_path: Path, monkeypatch):
    import socket

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))],
    )
    now = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
    cfg_off = {"paths": {"data_dir": str(tmp_path)}, "browser_fallback": {"enabled": False}}
    res_off = run_browser_fallback(cfg_off, url="https://docs.example.com", fetcher=lambda u: {"url": u, "title": "Docs", "html": "", "text": "ok"})
    assert res_off["ok"] is False
    assert res_off["blocked"] is True
    assert res_off["wall"] == "disabled"

    cfg_on = {
        "paths": {"data_dir": str(tmp_path)},
        "browser_fallback": {"enabled": True},
        "notifications": {"quiet_hours": "", "proactive_pings": {"enabled": True}},
    }
    spy = _SpyNotifier()

    # Captcha wall stops job, records needs_owner, pings "Blocked" via D6
    res_cap = run_browser_fallback(
        cfg_on,
        url="https://portal.example.com/data",
        task_title="Check vendor portal",
        fetcher=lambda u: {"url": u, "title": "Security check", "html": "<div class='cf-turnstile'>Verify you are human</div>", "text": "Verify you are human"},
        now=now,
        notifier=spy,
    )
    assert res_cap["ok"] is False
    assert res_cap["blocked"] is True
    assert res_cap["wall"] == "captcha"
    assert any("Blocked" in m and "Check vendor portal" in m for m in spy.messages)
    assert any(item.get("kind") == "browser_captcha" for item in needs_owner.open_items(cfg_on))

    # Clean public page succeeds
    res_ok = run_browser_fallback(
        cfg_on,
        url="https://docs.example.com/pricing",
        fetcher=lambda u: {"url": u, "title": "Info", "html": "<p>Status OK</p>", "text": "Status OK"},
        now=now,
        notifier=spy,
    )
    assert res_ok["ok"] is True
    assert res_ok["blocked"] is False
    assert "Status OK" in res_ok["text"]

    # Non-http URL rejected
    with pytest.raises(ValueError):
        run_browser_fallback(cfg_on, url="file:///etc/passwd", fetcher=lambda u: {})


def test_config_and_settings_declare_browser_fallback_off_by_default():
    cfg = yaml.safe_load(repo_config_file().read_text(encoding="utf-8"))
    assert cfg["browser_fallback"]["enabled"] is False
    assert "browser_fallback.enabled" in FIELDS

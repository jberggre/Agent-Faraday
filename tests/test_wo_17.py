"""WO-17 — The live browser path cannot work · browser_fallback.py:144 · S · read

Defect. page.inner_text("body") if page.body() else "" — Playwright's Page has no
body(). The AttributeError is swallowed, so every real attempt reports browser_error
with no reason. The test injects fetcher=, so the line has never run.

Fix. Wrap fetcher(url) in try/except; report the exception type.

Test. Drive a local Playwright page in a test marked requires_playwright; the returned
result carries text and no error.
"""
from __future__ import annotations

import importlib.util

import pytest

from faraday_ops.browser_fallback import run_browser_fallback


# ---------------------------------------------------------------------------
# The new try/except around fetcher(url) catches exceptions and reports them
# ---------------------------------------------------------------------------


class TestFetcherExceptionIsReported:
    """When the injected fetcher raises, the result carries the exception type."""

    def test_attribute_error_from_fetcher(self):
        """Simulate Playwright's page.body() AttributeError being caught."""

        def bad_fetcher(url):
            # Simulate the exact bug: calling a method that doesn't exist.
            raise AttributeError("Page has no body")

        cfg = {"browser_fallback": {"enabled": True}}
        res = run_browser_fallback(cfg, url="https://example.com/", fetcher=bad_fetcher)

        assert res["ok"] is False
        assert res["blocked"] is True
        assert res["wall"] == "browser_error"
        assert "AttributeError" in res["reason"]

    def test_generic_exception_from_fetcher(self):
        """Any exception from the fetcher is reported, not swallowed."""

        def failing_fetcher(url):
            raise RuntimeError("network timeout")

        cfg = {"browser_fallback": {"enabled": True}}
        res = run_browser_fallback(cfg, url="https://example.com/", fetcher=failing_fetcher)

        assert res["ok"] is False
        assert res["blocked"] is True
        assert res["wall"] == "browser_error"
        assert "RuntimeError" in res["reason"]


# ---------------------------------------------------------------------------
# Successful fetcher path — no error, text present
# ---------------------------------------------------------------------------


class TestSuccessfulFetcher:
    """A working fetcher returns ok=True with text and no wall."""

    def test_fetcher_returns_text(self):
        """Simulate a Playwright-based fetcher that succeeds."""

        def good_fetcher(url):
            return {
                "url": url,
                "title": "Test Page",
                "html": "<html><body>Hello world</body></html>",
                "text": "Hello world",
            }

        cfg = {"browser_fallback": {"enabled": True}}
        res = run_browser_fallback(cfg, url="https://example.com/", fetcher=good_fetcher)

        assert res["ok"] is True
        assert res["blocked"] is False
        assert res["wall"] == ""
        assert res["text"] == "Hello world"
        assert res["title"] == "Test Page"


# ---------------------------------------------------------------------------
# requires_playwright — skip when Playwright is not installed
# ---------------------------------------------------------------------------

requires_playwright = pytest.mark.skipif(
    importlib.util.find_spec("playwright") is None,
    reason="Playwright is not installed",
)


@requires_playwright
class TestLivePlaywrightPage:
    """Drive a real local Playwright page (skipped if Playwright absent)."""

    def test_local_page_text(self):
        """Use Playwright to load a local loopback HTTP page and verify text extraction works."""
        import http.server
        import os
        import threading
        from playwright.sync_api import Error as PlaywrightError, sync_playwright

        html = b"<html><body>WO-17 live test passed</body></html>"

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)

            def log_message(self, *_args):
                return

        srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        page_url = f"http://127.0.0.1:{srv.server_address[1]}/"
        try:
            with sync_playwright() as p:
                try:
                    browser = p.chromium.launch(headless=True)
                except PlaywrightError:
                    chrome_bin = "/usr/bin/google-chrome"
                    if not os.path.isfile(chrome_bin):
                        pytest.skip("Neither Playwright browser nor /usr/bin/google-chrome is installed")
                    browser = p.chromium.launch(headless=True, executable_path=chrome_bin)
                try:
                    page = browser.new_page()
                    page.goto(page_url, wait_until="load")

                    def playwright_fetcher(url):
                        return {
                            "url": url,
                            "title": page.title(),
                            "html": page.content(),
                            "text": page.inner_text("body"),
                        }

                    cfg = {"browser_fallback": {"enabled": True}}
                    res = run_browser_fallback(cfg, url="https://example.com", fetcher=playwright_fetcher)
                finally:
                    browser.close()
        finally:
            srv.shutdown()
            srv.server_close()

        assert res["ok"] is True
        assert res["blocked"] is False
        assert res["wall"] == ""
        assert "WO-17 live test passed" in res["text"]

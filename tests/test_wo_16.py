"""WO-16 — The 'sandboxed' browser is not sandboxed.

Defect: Only url.startswith(("http://", "https://")) is validated, then Playwright
launches Chromium on the host: metadata endpoints, private ranges and loopback all
pass. Shell commands go through egress_run plus an approval, and web_fetch does its
own public-IP peer check; this path bypasses both.

Fix: Two layers.
  (a) Refuse loopback, private, link-local and CGNAT targets before launch.
  (b) Run Chromium inside the sandbox via browser_runner + bubblewrap.

Tests verify:
  - http://169.254.169.254/ is refused before launch.
  - An allowlisted test host is fetched with sandboxed: true.
  - With bwrap unavailable the result is a refusal, never an unsandboxed launch.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from faraday_ops.browser_fallback import _is_safe_url, run_browser_fallback


@pytest.fixture(autouse=True)
def _linux(monkeypatch):
    """The sandboxed browser is bubblewrap only; macOS has the one test that says so."""
    monkeypatch.setattr(sys, "platform", "linux")


def test_macos_says_the_browser_is_not_there_yet(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    res = run_browser_fallback({"browser_fallback": {"enabled": True}}, url="https://example.com/")
    assert (res["ok"], res["wall"]) == (False, "sandbox_unavailable") and "macOS" in res["reason"]


# ---------------------------------------------------------------------------
# Unsafe URLs are refused before any browser launch
# ---------------------------------------------------------------------------


class TestUnsafeURLsAreRefusedBeforeLaunch:
    """Dangerous targets must be blocked with wall='unsafe_url'."""

    def test_metadata_endpoint_refused(self):
        cfg = {"browser_fallback": {"enabled": True}}
        res = run_browser_fallback(cfg, url="http://169.254.169.254/latest/meta-data/")
        assert res["ok"] is False
        assert res["blocked"] is True
        assert res["wall"] == "unsafe_url"

    def test_loopback_refused(self):
        cfg = {"browser_fallback": {"enabled": True}}
        res = run_browser_fallback(cfg, url="http://127.0.0.1:8080/")
        assert res["ok"] is False
        assert res["blocked"] is True
        assert res["wall"] == "unsafe_url"

    def test_private_10_refused(self):
        cfg = {"browser_fallback": {"enabled": True}}
        res = run_browser_fallback(cfg, url="http://10.0.0.1/")
        assert res["ok"] is False
        assert res["blocked"] is True
        assert res["wall"] == "unsafe_url"

    def test_link_local_refused(self):
        cfg = {"browser_fallback": {"enabled": True}}
        res = run_browser_fallback(cfg, url="http://169.254.1.1/")
        assert res["ok"] is False
        assert res["blocked"] is True
        assert res["wall"] == "unsafe_url"

    def test_cgnat_refused(self):
        cfg = {"browser_fallback": {"enabled": True}}
        res = run_browser_fallback(cfg, url="http://100.64.0.1/")
        assert res["ok"] is False
        assert res["blocked"] is True
        assert res["wall"] == "unsafe_url"

    def test_private_172_refused(self):
        cfg = {"browser_fallback": {"enabled": True}}
        res = run_browser_fallback(cfg, url="http://172.16.0.1/")
        assert res["ok"] is False
        assert res["blocked"] is True
        assert res["wall"] == "unsafe_url"

    def test_private_192_refused(self):
        cfg = {"browser_fallback": {"enabled": True}}
        res = run_browser_fallback(cfg, url="http://192.168.1.1/")
        assert res["ok"] is False
        assert res["blocked"] is True
        assert res["wall"] == "unsafe_url"


# ---------------------------------------------------------------------------
# Sandboxed launch works (mocked)
# ---------------------------------------------------------------------------


class TestSandboxedLaunchWorks:
    """A valid public URL should be fetched sandboxed."""

    def test_sandboxed_true_in_output(self):
        """Mock subprocess.run to return sandboxed=true and verify ok=True."""
        cfg = {"browser_fallback": {"enabled": True}}
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({
            "sandboxed": True,
            "url": "https://example.com/",
            "title": "Example Domain",
            "text": "This domain is for use in illustrative examples.",
            "html": "<html><body>Example</body></html>",
        })
        mock_result.stderr = ""

        with patch("faraday_ops.browser_fallback.shutil.which", return_value="/usr/bin/bwrap"), \
             patch("faraday_ops.browser_fallback.subprocess.run", return_value=mock_result), \
             patch("faraday_ops.browser_fallback.Path.cwd", return_value=Path("/tmp/fake")):

            res = run_browser_fallback(cfg, url="https://example.com/")

        assert res["ok"] is True
        assert res["blocked"] is False
        assert res["wall"] == ""
        assert res["title"] == "Example Domain"
        assert res["text"] == "This domain is for use in illustrative examples."

    def test_sandbox_argv_contains_chromium_flags(self):
        """Verify sandbox.wrap receives argv with Chromium flags."""
        cfg = {"browser_fallback": {"enabled": True}}
        captured_argv = []

        def capture_wrap(argv, workspace, mode, network=False, proxy=None):
            captured_argv.extend(argv)
            return ["bwrap", "--fake"] + argv

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({
            "sandboxed": True,
            "url": "https://example.com/",
            "title": "",
            "text": "",
            "html": "",
        })
        mock_result.stderr = ""

        with patch("faraday_ops.browser_fallback.shutil.which", return_value="/usr/bin/bwrap"), \
             patch("faraday_ops.browser_fallback.subprocess.run", return_value=mock_result), \
             patch("faraday_ops.browser_fallback.Path.cwd", return_value=Path("/tmp/fake")), \
             patch("faraday_ops.workbench.sandbox.wrap", side_effect=capture_wrap):

            run_browser_fallback(cfg, url="https://example.com/")

        # The argv should contain the browser_runner module invocation
        assert "-m" in captured_argv
        assert "faraday_ops.browser_runner" in captured_argv


# ---------------------------------------------------------------------------
# bwrap unavailable → refusal, never unsandboxed launch
# ---------------------------------------------------------------------------


class TestBwrapUnavailableRefuses:
    """When bubblewrap is not installed, the function must refuse."""

    def test_no_bwrap_returns_blocked(self):
        cfg = {"browser_fallback": {"enabled": True}}

        with patch("faraday_ops.browser_fallback.shutil.which", return_value=None), \
             patch("faraday_ops.browser_fallback.Path.cwd", return_value=Path("/tmp/fake")):

            res = run_browser_fallback(cfg, url="https://example.com/")

        assert res["ok"] is False
        assert res["blocked"] is True
        assert res["wall"] == "sandbox_unavailable"


# ---------------------------------------------------------------------------
# Exception details are preserved
# ---------------------------------------------------------------------------


class TestExceptionDetailsPreserved:
    """Exceptions during sandboxed execution include type name and message."""

    def test_exception_includes_type_and_message(self):
        cfg = {"browser_fallback": {"enabled": True}}

        def raise_timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[0], 60)

        with patch("faraday_ops.browser_fallback.shutil.which", return_value="/usr/bin/bwrap"), \
             patch("faraday_ops.browser_fallback.subprocess.run", side_effect=raise_timeout), \
             patch("faraday_ops.browser_fallback.Path.cwd", return_value=Path("/tmp/fake")):

            res = run_browser_fallback(cfg, url="https://example.com/")

        assert res["ok"] is False
        assert res["blocked"] is True
        assert res["wall"] == "browser_error"
        assert "TimeoutExpired" in res["reason"]


# ---------------------------------------------------------------------------
# _is_safe_url unit tests
# ---------------------------------------------------------------------------


class TestIsSafeUrl:
    """Direct unit tests for the URL safety helper."""

    def test_http_is_safe(self, monkeypatch):
        import socket

        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))],
        )
        assert _is_safe_url("http://example.com/") is True

    def test_https_is_safe(self, monkeypatch):
        import socket

        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))],
        )
        assert _is_safe_url("https://example.com/") is True

    def test_non_http_refused(self):
        assert _is_safe_url("ftp://example.com/") is False
        assert _is_safe_url("file:///etc/passwd") is False
        assert _is_safe_url("javascript:alert(1)") is False

    def test_loopback_ip_refused(self):
        assert _is_safe_url("http://127.0.0.1/") is False
        assert _is_safe_url("http://127.255.255.255/") is False

    def test_private_ranges_refused(self):
        assert _is_safe_url("http://10.0.0.1/") is False
        assert _is_safe_url("http://172.16.0.1/") is False
        assert _is_safe_url("http://192.168.1.1/") is False

    def test_link_local_refused(self):
        assert _is_safe_url("http://169.254.169.254/") is False

    def test_cgnat_refused(self):
        assert _is_safe_url("http://100.64.0.1/") is False

    def test_unspecified_and_mapped_addresses_refused(self):
        assert _is_safe_url("http://0.0.0.0/") is False
        assert _is_safe_url("http://[::ffff:127.0.0.1]/") is False

"""Tests for the shared HTTP/credential hardening helpers."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from faraday_ops.usage_monitor.codemode.adapters.base import (
    ProviderError,
    load_json,
    request_json,
    sanitize_detail,
)


def http_error(code: int, body: bytes = b"", headers: dict | None = None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://example.test/usage",
        code,
        "error",
        headers or {},
        io.BytesIO(body),
    )


class HttpErrorTests(unittest.TestCase):
    def test_auth_error_keeps_status(self):
        with mock.patch("urllib.request.urlopen", side_effect=http_error(401)):
            with self.assertRaises(ProviderError) as caught:
                request_json("https://example.test/usage")
        self.assertEqual(caught.exception.status, 401)
        self.assertTrue(caught.exception.auth_failed)
        self.assertIn("Sign-in rejected", caught.exception.message)

    def test_rate_limit_uses_retry_after(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=http_error(429, headers={"Retry-After": "45"}),
        ):
            with self.assertRaises(ProviderError) as caught:
                request_json("https://example.test/usage")
        self.assertEqual(caught.exception.status, 429)
        self.assertIn("45", caught.exception.hint)

    def test_server_error_body_is_redacted(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=http_error(503, b'bad token=super-secret-value'),
        ):
            with self.assertRaises(ProviderError) as caught:
                request_json("https://example.test/usage")
        self.assertEqual(caught.exception.status, 503)
        self.assertNotIn("super-secret-value", caught.exception.hint)


class DetailTests(unittest.TestCase):
    def test_sanitize_detail_redacts_tokens(self):
        text = sanitize_detail(
            "Authorization: Bearer abcdefghijklmnop token=super-secret-value "
            "github_pat_abcdefghijklmnopqrstuvwxyz123456"
        )
        self.assertNotIn("abcdefghijklmnop", text)
        self.assertNotIn("super-secret-value", text)
        self.assertIn("[redacted]", text)

    def test_load_json_rejects_invalid_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.json"
            path.write_text("{ nope", encoding="utf-8")
            with self.assertRaises(ProviderError):
                load_json(path)
            good = Path(directory) / "good.json"
            good.write_text(json.dumps({"ok": True}), encoding="utf-8")
            self.assertEqual(load_json(good), {"ok": True})


if __name__ == "__main__":
    unittest.main()

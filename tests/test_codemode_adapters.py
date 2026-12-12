"""Adapter parsing tests — fixtures only, no network, no credentials."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import timezone
from pathlib import Path
from unittest import mock

from faraday_ops.usage_monitor.codemode.adapters import antigravity, claude, copilot, freebuff
from faraday_ops.usage_monitor.codemode.adapters.base import ProviderError, num, parse_iso, standard_usage
from faraday_ops.usage_monitor.codemode.model import fmt_amount
from faraday_ops.usage_monitor.codemode.providers import make_id


class CopilotTests(unittest.TestCase):
    def test_premium_window_and_unlimited_chat(self):
        usage = copilot.parse(
            {
                "copilot_plan": "pro",
                "quota_reset_date_utc": "2026-12-01T00:00:00Z",
                "token_based_billing": True,
                "quota_snapshots": {
                    "premium_interactions": {
                        "entitlement": "300",
                        "remaining": 240,
                        "percent_remaining": 80,
                        "unlimited": False,
                    },
                    "chat": {"unlimited": True, "entitlement": -1, "remaining": -1},
                    "completions": {"entitlement": 0, "remaining": 0, "percent_remaining": 0},
                },
            }
        )
        self.assertEqual(usage.plan, "Copilot Pro")
        self.assertEqual(len(usage.windows), 2)
        premium, chat = usage.windows
        self.assertAlmostEqual(premium.used_percent(), 20.0)
        self.assertEqual(premium.used, 60)
        self.assertEqual(premium.limit, 300)
        self.assertEqual(premium.unit, "credits")
        self.assertIsNotNone(premium.resets_at)
        self.assertTrue(chat.unlimited)
        self.assertIsNone(chat.used_percent())

    def test_zero_premium_pool_is_not_reported_as_used_up(self):
        with self.assertRaises(ProviderError):
            copilot.parse(
                {
                    "quota_snapshots": {
                        "premium_interactions": {"entitlement": 0, "remaining": 0, "percent_remaining": 0}
                    }
                }
            )


class ClaudeTests(unittest.TestCase):
    def test_windows_and_extra_usage(self):
        usage = claude.parse(
            {
                "five_hour": {"utilization": 43.0, "resets_at": "2026-11-29T10:00:00Z"},
                "seven_day": {"utilization": 61.2, "resets_at": "2026-12-02T10:00:00Z"},
                "seven_day_opus": None,
                "extra_usage": {"is_enabled": True, "monthly_limit": 5000, "used_credits": 1250},
            }
        )
        self.assertEqual([w.label for w in usage.windows], ["Session · 5h", "Week", "Extra usage"])
        self.assertAlmostEqual(usage.windows[0].used_percent(), 43.0)
        self.assertAlmostEqual(usage.windows[2].used, 12.5)
        self.assertAlmostEqual(usage.windows[2].limit, 50.0)
        self.assertEqual(usage.windows[2].unit, "$")

    def test_empty_payload_is_an_error(self):
        with self.assertRaises(ProviderError):
            claude.parse({"five_hour": None})


class FreebuffTests(unittest.TestCase):
    def test_subscription_usage(self):
        usage = freebuff.parse(
            {
                "status": "ended",
                "subscription": {
                    "plan": "Pro",
                    "usage": {
                        "dayUsed": 2,
                        "dayLimit": 6,
                        "fiveDayUsed": 7,
                        "fiveDayLimit": 30,
                        "monthUsed": 18,
                        "monthLimit": 120,
                        "dayPremiumUsed": 1,
                        "dayPremiumLimit": 6,
                        "dayResetAt": "2026-11-30T08:00:00Z",
                        "periodEndsAt": "2026-12-11T08:00:00Z",
                    },
                },
            }
        )
        self.assertEqual(usage.plan, "Pro")
        self.assertEqual([w.label for w in usage.windows], ["Today", "5-day", "Plan period", "Premium today"])
        self.assertAlmostEqual(usage.windows[0].used_percent(), 100 / 3)
        self.assertIsNotNone(usage.windows[0].resets_at)

    def test_keychain_fallback_when_file_has_no_token(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "credentials.json"
            path.write_text('{"default": {"tokenStore": "keychain"}}', encoding="utf-8")
            spec = {"token_file": str(path)}
            with (
                mock.patch.dict(os.environ, {"FREEBUFF_TOKEN": "", "CODEBUFF_TOKEN": ""}),
                mock.patch("faraday_ops.usage_monitor.codemode.adapters.freebuff.read_keychain", return_value="keychain-token") as reader,
            ):
                token, source = freebuff._resolve(spec)
        self.assertEqual(token, "keychain-token")
        self.assertEqual(source, "OS keychain (freebuff-cli)")
        reader.assert_called_once()

    def test_free_windows_fallback(self):
        usage = freebuff.parse(
            {
                "status": "none",
                "freeWindows": {
                    "dayUsed": 1,
                    "dayLimit": 6,
                    "weekUsed": 4,
                    "weekLimit": 30,
                    "monthUsed": 9,
                    "monthLimit": 120,
                    "dayResetAt": "2026-11-30T08:00:00Z",
                },
            }
        )
        self.assertEqual(len(usage.windows), 3)
        self.assertEqual(usage.windows[1].label, "This week")


class AntigravityTests(unittest.TestCase):
    def test_remaining_fraction_becomes_used_percent(self):
        usage = antigravity.parse(
            {
                "response": {
                    "groups": [
                        {
                            "displayName": "Gemini Models",
                            "buckets": [
                                {"bucketId": "gemini-5h", "remainingFraction": 0.5672253, "resetTime": "2026-11-29T17:47:00Z"},
                                {"bucketId": "gemini-weekly", "remainingFraction": 0.9191212, "resetTime": "2026-12-02T17:47:00Z"},
                            ],
                        },
                        {
                            "displayName": "Claude and GPT models",
                            "buckets": [
                                {"bucketId": "3p-5h", "remainingFraction": 0.25},
                                {"bucketId": "3p-weekly", "remainingFraction": 1},
                            ],
                        },
                    ]
                }
            }
        )
        self.assertEqual(
            [w.label for w in usage.windows],
            ["Gemini · 5h", "Gemini · week", "Claude/GPT · 5h", "Claude/GPT · week"],
        )
        self.assertAlmostEqual(usage.windows[0].used_percent(), 43.3, places=1)
        self.assertAlmostEqual(usage.windows[1].used_percent(), 8.1, places=1)
        self.assertAlmostEqual(usage.windows[2].used_percent(), 75.0)
        self.assertAlmostEqual(usage.windows[3].used_percent(), 0.0)

    def test_keychain_fallback_reads_nested_session(self):
        with tempfile.TemporaryDirectory() as directory:
            spec = {"token_file": str(Path(directory) / "missing-token")}
            secret = '{"token": {"access_token": "access", "refresh_token": "refresh"}}'
            with (
                mock.patch.dict(os.environ, {"ANTIGRAVITY_ACCESS_TOKEN": ""}),
                mock.patch("faraday_ops.usage_monitor.codemode.adapters.antigravity.read_keychain", return_value=secret),
            ):
                session, source = antigravity._session_with_source(spec)
        self.assertEqual(session["access_token"], "access")
        self.assertEqual(session["refresh_token"], "refresh")
        self.assertEqual(source, "OS keychain (gemini/antigravity)")

    def test_no_buckets_is_an_error(self):
        with self.assertRaises(ProviderError):
            antigravity.parse({"response": {"groups": []}})

    def test_expired_token_is_detected_from_keychain_expiry(self):
        self.assertTrue(
            antigravity._expired(
                {
                    "access_token": "stale",
                    "expiry": "2020-11-29T09:37:53.637006069-07:00",
                }
            )
        )
        self.assertFalse(
            antigravity._expired(
                {"access_token": "fresh", "expiry": "2999-01-01T00:00:00Z"}
            )
        )
        self.assertFalse(antigravity._expired({"access_token": "no-expiry"}))

    def test_expired_keychain_session_is_renewed_through_agy(self):
        stale = '{"token": {"access_token": "stale", "refresh_token": "refresh", "expiry": "2020-01-01T00:00:00Z"}}'
        fresh = '{"token": {"access_token": "fresh", "refresh_token": "refresh", "expiry": "2999-01-01T00:00:00Z"}}'
        payload = {
            "response": {
                "groups": [
                    {
                        "buckets": [
                            {"bucketId": "gemini-5h", "remainingFraction": 0.5}
                        ]
                    }
                ]
            }
        }
        with tempfile.TemporaryDirectory() as directory:
            spec = {"token_file": str(Path(directory) / "missing-token")}
            with (
                mock.patch.dict(os.environ, {"ANTIGRAVITY_ACCESS_TOKEN": ""}),
                mock.patch(
                    "faraday_ops.usage_monitor.codemode.adapters.antigravity.read_keychain",
                    side_effect=[stale, fresh],
                ),
                mock.patch("faraday_ops.usage_monitor.codemode.adapters.antigravity._last_agy_attempt", None),
                mock.patch("faraday_ops.usage_monitor.codemode.adapters.antigravity.subprocess.run") as runner,
                mock.patch(
                    "faraday_ops.usage_monitor.codemode.adapters.antigravity._quota", return_value=payload
                ) as quota,
            ):
                usage = antigravity.fetch(spec)
        self.assertEqual([w.label for w in usage.windows], ["Gemini · 5h"])
        self.assertAlmostEqual(usage.windows[0].used_percent(), 50.0)
        # A fixed, shell-free command; the token never reaches argv.
        self.assertEqual(runner.call_args.args[0], ["agy", "models"])
        self.assertNotIn("shell", runner.call_args.kwargs)
        self.assertEqual(quota.call_args.args[0], "fresh")

    def test_agy_fallback_can_be_disabled(self):
        self.assertEqual(antigravity._agy_command({"agy_refresh": False}), [])
        self.assertEqual(
            antigravity._agy_command({"agy_command": "/opt/bin/agy"}),
            ["/opt/bin/agy"],
        )
        with mock.patch("faraday_ops.usage_monitor.codemode.adapters.antigravity._refresh_via_agy") as refresh:
            renewed = antigravity._renew(
                {"access_token": "expired"},
                {"type": "antigravity"},
                allow_agy=False,
            )
        self.assertIsNone(renewed)
        refresh.assert_not_called()


class CustomShapeTests(unittest.TestCase):
    def test_counts_and_percent(self):
        usage = standard_usage(
            {
                "plan": "Pro",
                "windows": [
                    {"label": "Daily", "used": 3, "limit": 10, "unit": "hours"},
                    {"label": "Weekly", "percent": 42.5, "resets_at": "2026-12-01T00:00:00Z"},
                ],
            }
        )
        self.assertEqual(usage.plan, "Pro")
        self.assertAlmostEqual(usage.windows[0].used_percent(), 30.0)
        self.assertAlmostEqual(usage.windows[1].used_percent(), 42.5)

    def test_missing_windows_is_an_error(self):
        with self.assertRaises(ProviderError):
            standard_usage({"plan": "Pro"})


class HelperTests(unittest.TestCase):
    def test_parse_iso_seconds_milliseconds_and_zero(self):
        self.assertIsNone(parse_iso(0))
        self.assertEqual(parse_iso(1_800_000_000).year, 2027)
        self.assertEqual(parse_iso(1_800_000_000_000).year, 2027)
        parsed = parse_iso("2026-12-01T00:00:00Z")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.tzinfo, timezone.utc)

    def test_amounts_singularise_units(self):
        self.assertEqual(fmt_amount(1, "sessions"), "1 session")
        self.assertEqual(fmt_amount(6, "sessions"), "6 sessions")
        self.assertEqual(fmt_amount(12.5, "$"), "$12.50")
        self.assertEqual(fmt_amount(1.0, "hours"), "1 hour")

    def test_num_accepts_numeric_strings(self):
        self.assertEqual(num(" 1,200 "), 1200.0)
        self.assertIsNone(num(True))
        self.assertIsNone(num("n/a"))

    def test_provider_ids_are_unique(self):
        used: set[str] = set()
        first = make_id({"type": "http", "label": "Other"}, 0, used)
        second = make_id({"type": "http", "label": "Other"}, 1, used)
        self.assertEqual(first, "http")
        self.assertEqual(second, "http-2")


if __name__ == "__main__":
    unittest.main()

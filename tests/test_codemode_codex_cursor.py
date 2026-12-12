"""Recorded-shape tests for the Codex and Cursor adapters."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from faraday_ops.usage_monitor.codemode.adapters import codex, cursor
from faraday_ops.usage_monitor.codemode.adapters.base import ProviderError


class CodexTests(unittest.TestCase):
    def test_duration_labels_and_additional_limits(self):
        usage = codex.parse(
            {
                "plan_type": "plus",
                "rate_limit": {
                    "limit_reached": False,
                    "primary_window": {
                        "used_percent": 34,
                        "limit_window_seconds": 604800,
                        "reset_at": 1780192198,
                    },
                    "secondary_window": {
                        "used_percent": 7,
                        "limit_window_seconds": 18000,
                        "reset_at": 1779754106,
                    },
                },
                "additional_rate_limits": [
                    {
                        "title": "Codex Spark 5-hour",
                        "primary_window": {
                            "used_percent": 12,
                            "limit_window_seconds": 18000,
                        },
                    }
                ],
            }
        )
        self.assertEqual(usage.plan, "Plus")
        self.assertEqual([w.label for w in usage.windows], ["Weekly", "5-hour", "Codex Spark 5-hour"])
        self.assertAlmostEqual(usage.windows[0].used_percent(), 34.0)
        self.assertEqual(usage.windows[1].used_percent(), 7.0)
        self.assertIsNotNone(usage.windows[0].resets_at)

    def test_empty_payload_is_an_error(self):
        with self.assertRaises(ProviderError):
            codex.parse({"plan_type": "free", "rate_limit": None})

    def test_explicit_token_survives_a_malformed_auth_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "auth.json"
            path.write_text("{ not json", encoding="utf-8")
            token, account = codex._credentials({"token": "token", "token_file": path})
        self.assertEqual(token, "token")
        self.assertEqual(account, "")

    def test_reads_token_account_and_id_token_claim(self):
        id_token = "x." + (
            __import__("base64").urlsafe_b64encode(
                json.dumps({"https://api.openai.com/auth": {"chatgpt_account_id": "acct-from-jwt"}}).encode()
            ).decode().rstrip("=")
        ) + ".y"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "auth.json"
            path.write_text(
                json.dumps({"tokens": {"access_token": "token", "id_token": id_token}}),
                encoding="utf-8",
            )
            token, account = codex._credentials({"token_file": path})
        self.assertEqual(token, "token")
        self.assertEqual(account, "acct-from-jwt")


class CursorTests(unittest.TestCase):
    def test_current_period_percentages_and_on_demand(self):
        usage = cursor.parse(
            {
                "billingCycleEnd": "1771077734000",
                "planUsage": {
                    "totalSpend": 23222,
                    "remaining": 16778,
                    "limit": 40000,
                    "autoPercentUsed": 0,
                    "apiPercentUsed": 46.444,
                    "totalPercentUsed": 15.48,
                },
                "spendLimitUsage": {
                    "individualLimit": 10000,
                    "individualUsed": 2000,
                },
            },
            plan="Pro",
        )
        self.assertEqual(usage.plan, "Pro")
        self.assertEqual(
            [w.label for w in usage.windows],
            ["Total usage", "Auto usage", "API usage", "On-demand"],
        )
        self.assertAlmostEqual(usage.windows[0].used_percent(), 15.48)
        self.assertAlmostEqual(usage.windows[1].used_percent(), 0.0)
        self.assertAlmostEqual(usage.windows[2].used_percent(), 46.444)
        self.assertAlmostEqual(usage.windows[3].used, 20.0)
        self.assertAlmostEqual(usage.windows[3].limit, 100.0)
        self.assertEqual(usage.windows[3].unit, "$")

    def test_team_dollar_fallback(self):
        usage = cursor.parse(
            {
                "billingCycleEnd": "1771077734000",
                "planUsage": {"totalSpend": 23222, "remaining": 16778, "limit": 40000},
            }
        )
        total = usage.windows[0]
        self.assertEqual(total.label, "Total usage")
        self.assertAlmostEqual(total.used, 232.22)
        self.assertAlmostEqual(total.limit, 400.0)
        self.assertEqual(total.unit, "$")

    def test_state_database_token_and_membership(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.vscdb"
            connection = sqlite3.connect(path)
            connection.execute("CREATE TABLE ItemTable (key TEXT, value TEXT)")
            connection.executemany(
                "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
                [
                    ("cursorAuth/accessToken", "sub%3A%3Ajwt-token"),
                    ("cursorAuth/stripeMembershipType", "ultra"),
                ],
            )
            connection.commit()
            connection.close()
            token, plan = cursor._read_state(path)
        self.assertEqual(token, "jwt-token")
        self.assertEqual(plan, "ultra")

    def test_empty_payload_is_an_error(self):
        with self.assertRaises(ProviderError):
            cursor.parse({"planUsage": {}})


if __name__ == "__main__":
    unittest.main()

"""The scoreboard must report the newest run's reason, not the oldest."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from faraday_ops import offload


def _write_transcript(directory, name: str, reason: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "provider": "alpha",
        "ok": False,
        "ran": True,
        "duration_ms": 10,
        "reason": reason,
    }
    (directory / name).write_text(json.dumps(payload), encoding="utf-8")


def test_last_reason_is_the_newest_runs_reason(tmp_path) -> None:
    logs = tmp_path / "logs"
    _write_transcript(logs, "20261201T100000000000-alpha-aaaaaaaa.json", "old failure")
    _write_transcript(logs, "20261202T100000000000-alpha-bbbbbbbb.json", "new failure")

    board = offload.scoreboard({}, days=30, log_dir=logs, now=datetime(2026, 12, 3, tzinfo=UTC))

    assert board["providers"]["alpha"]["last_reason"] == "new failure"


def test_a_single_run_gives_its_own_reason(tmp_path) -> None:
    logs = tmp_path / "logs"
    _write_transcript(logs, "20261201T100000000000-alpha-aaaaaaaa.json", "old failure")

    board = offload.scoreboard({}, days=30, log_dir=logs, now=datetime(2026, 12, 3, tzinfo=UTC))

    assert board["providers"]["alpha"]["last_reason"] == "old failure"
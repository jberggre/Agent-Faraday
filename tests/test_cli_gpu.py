"""`faraday gpu`: look at today's GPU-minute budget, extend it, or start it again."""
from __future__ import annotations

import io
import json
from contextlib import redirect_stdout

from faraday_ops import budget, cli, config as config_mod


def _gpu(*argv: str) -> tuple[int, dict]:
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(["gpu", *argv])
    text = out.getvalue().strip()
    return code, (json.loads(text) if text.startswith("{") else {"text": text})


def _cap() -> float:
    return budget.base_cap(config_mod.load())


def test_status_reports_spent_cap_and_remaining() -> None:
    code, payload = _gpu()
    assert code == 0
    assert payload["cap"] == _cap() and payload["spent"] == 0.0 and payload["remaining"] == _cap()
    assert payload["extend_step_minutes"] == 60


def test_extend_defaults_to_the_configured_step_and_takes_an_explicit_amount() -> None:
    code, payload = _gpu("extend")
    assert code == 0 and payload["cap"] == _cap() + 60
    code, payload = _gpu("extend", "30")
    assert code == 0 and payload["cap"] == _cap() + 90 and payload["extra"] == 90.0
    assert _gpu()[1]["cap"] == _cap() + 90  # and status sees it


def test_a_nonsense_extension_is_a_clear_refusal_not_a_traceback() -> None:
    code, payload = _gpu("extend", "-5")
    assert code == 2 and "minutes" in payload["text"]


def test_reset_needs_yes_and_then_starts_the_day_over() -> None:
    _gpu("extend", "30")
    code, payload = _gpu("reset")
    assert code == 2 and "--yes" in payload["text"]
    assert _gpu()[1]["extra"] == 30.0  # nothing changed
    code, payload = _gpu("reset", "--yes")
    assert code == 0 and payload["extra"] == 0.0 and payload["spent"] == 0.0

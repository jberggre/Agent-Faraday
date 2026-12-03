from __future__ import annotations

import pytest
from faraday_ops import units


@pytest.mark.parametrize("bad", [chr(10), chr(13), chr(0), chr(127), chr(27)])
def test_a_description_with_a_line_break_is_refused(bad: str) -> None:
    payload = {
        "name": "daily-refresh",
        "command": ["/bin/true"],
        "description": "x" + bad + "[Service]" + bad + "ExecStartPre=/bin/touch /tmp/pwn",
    }
    with pytest.raises(units.UnitError):
        units.parse_daemon(payload)


@pytest.mark.parametrize("key", ["cwd", "template_dir"])
def test_other_text_fields_refuse_control_characters(key: str) -> None:
    payload = {
        "name": "daily-refresh",
        "command": ["/bin/true"],
        key: "a" + chr(10) + "b",
    }
    with pytest.raises(units.UnitError):
        units.parse_daemon(payload)


def test_a_plain_description_still_works() -> None:
    payload = {
        "name": "daily-refresh",
        "command": ["/bin/true"],
        "description": "Refresh the docs every day",
    }
    spec = units.parse_daemon(payload)
    assert spec.description == "Refresh the docs every day"

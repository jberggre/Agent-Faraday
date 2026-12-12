"""Pure-logic tests for the Tk desktop probe's comparison layer.

These tests never open a real Tk window. They exercise the comparison function
that checks whether the event log matches what was requested.
"""
from __future__ import annotations

from faraday_ops.desktop_probe_tk import compare_log


def test_probe_flags_a_wrong_character():
    """A log in which '@' arrived as '2' is reported as one mismatch naming both."""
    requested = "H@é€\n"
    log = [
        {"kind": "key", "char": "H"},
        {"kind": "key", "char": "2"},   # wrong: should be @
        {"kind": "key", "char": "é"},
        {"kind": "key", "char": "€"},
        {"kind": "key", "char": "\n"},
    ]
    result = compare_log(requested, log)
    assert result["ok"] is False
    assert len(result["mismatches"]) == 1
    mismatch = result["mismatches"][0]
    assert mismatch["index"] == 1
    assert mismatch["expected"] == "@"
    assert mismatch["got"] == "2"
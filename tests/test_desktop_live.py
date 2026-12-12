"""The real XTEST path, proved against a window Faraday owns.

This is the test that closes the gap the fake backend cannot: it creates a real
window on the live X server and drives it with real XTEST input through
`faraday_ops.desktop` — the same entry points an owner command uses, under a real
grant. It skips when there is no X display or no XTEST extension, so a headless
CI stays green.

It is **opt-in**, because a suite run should never take the keyboard: set
`FARADAY_DESKTOP_LIVE=1` to run it. The documented proof is
`python -m faraday_ops desktop selftest`; this test is the same sequence in
pytest form for when you want it in a run:

    FARADAY_DESKTOP_LIVE=1 .venv/bin/python -m pytest tests/test_desktop_live.py

It takes the keyboard focus for a few seconds and types into its own window only.

The same run proves the grant's window allowlist on the live server: a second
window it creates and the grant does not allow is refused for a pointer position
and for a typing target, an unlisted window is refused rather than guessed at,
and the window the grant names is still typed into and clicked.
"""
from __future__ import annotations

import os

import pytest

from faraday_ops import config, desktop, desktop_probe

OPT_IN_ENV = "FARADAY_DESKTOP_LIVE"


def _opted_in() -> bool:
    return os.environ.get(OPT_IN_ENV) == "1"


def _x11_ready() -> bool:
    if not os.environ.get("DISPLAY"):
        return False
    try:
        return bool(desktop.capabilities(config.load())["available"])
    except Exception:  # noqa: BLE001 - any failure here means "not on this host"
        return False


@pytest.mark.skipif(
    not _opted_in(),
    reason=f"real XTEST input is opt-in; set {OPT_IN_ENV}=1 to run it",
)
def test_real_xtest_input_lands_in_a_window_faraday_owns(tmp_path, monkeypatch):
    if not _x11_ready():
        pytest.skip("no X display with XTEST on this host")
    monkeypatch.delenv("FARADAY_NO_REAL_DESKTOP", raising=False)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    cfg = config.load()
    assert desktop.grant(cfg, 3, "pytest: prove the real XTEST path", actor="pytest")["ok"]
    report = desktop_probe.run_selftest(cfg)
    failed = [check for check in report.get("checks", []) if not check["ok"]]
    assert report["ok"], failed or report.get("reason")
    names = {check["check"] for check in report["checks"]}
    for required in (
        "typed text matches",
        "capitals and shifted symbols held shift",
        "ctrl+l arrived with control held",
        "one left click at the requested point",
        "a double click is two presses at one point",
        "scrolling +3 is three wheel-up presses (button 4)",
        "scrolling -2 is two wheel-down presses (button 5)",
        "the window under the pointer resolves with its title and class",
        "an allowlisted grant types into the window it names",
        "an allowlisted grant clicks inside the window it names",
        "a pointer target outside the allowlist is refused",
        "a typing target outside the allowlist is refused",
        "the allowlist refusal is journalled",
        "an unlisted target is refused, not guessed",
    ):
        assert required in names, f"the selftest did not report {required!r}"

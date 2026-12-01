"""What a new owner's first pages need: they must not break on an empty machine."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from faraday_ops import state_view, units
from faraday_ops.workbench import store

WEB = Path(__file__).resolve().parent.parent / "web" / "workbench"


@pytest.mark.parametrize(("lock", "state", "pid"), [({}, "stopped", None), ({"pid": 77}, "running", 77)])
def test_a_machine_with_no_declared_services_still_has_a_page(monkeypatch, lock, state, pid):
    monkeypatch.setattr(units, "load", lambda *_a, **_k: [])
    monkeypatch.setattr(units, "runtime", lambda *_a, **_k: [])
    rows = state_view._daemons({}, {"lock_holder": lock})
    assert [(row.name, row.state, row.pid) for row in rows] == [("daemon", state, pid)]


def test_the_browser_knows_every_preference_the_server_keeps():
    text = (WEB / "state.js").read_text(encoding="utf-8")
    block = re.search(r"DEFAULT_PREFERENCES = Object\.freeze\(\{(.*?)\n\}\);", text, re.S)[1]
    assert set(re.findall(r"^  (\w+):", block, re.M)) == set(store.PREFERENCE_DEFAULTS)

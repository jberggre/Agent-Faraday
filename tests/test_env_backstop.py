"""A thread that outlives its test must never reach the owner's real home.

The per-test fixture in conftest.py restores the environment when a test ends,
so a run thread still alive after teardown would resolve paths.home() to the
real ~/.faraday. The session-scoped backstop fixture keeps the machine-state
variables pointed at a session folder for the whole run, and never restores
them.
"""
from __future__ import annotations

import os
from pathlib import Path

from faraday_ops import paths


def test_a_thread_outliving_its_test_still_sees_a_test_home(monkeypatch):
    monkeypatch.undo()  # exactly what a leftover thread sees after this test's teardown
    assert "FARADAY_HOME" in os.environ
    real_home = Path.home() / ".faraday"
    assert Path(os.environ["FARADAY_HOME"]) != real_home
    assert real_home not in Path(os.environ["FARADAY_HOME"]).parents
    assert "session-backstop" in str(paths.home())


def test_the_data_dir_and_xdg_config_are_backstopped_too(monkeypatch):
    monkeypatch.undo()
    assert "FARADAY_DATA_DIR" in os.environ
    assert "XDG_CONFIG_HOME" in os.environ
    assert "session-backstop" in os.environ["FARADAY_DATA_DIR"]
    assert "session-backstop" in os.environ["XDG_CONFIG_HOME"]


def test_a_test_still_gets_its_own_home(tmp_path):
    assert "FARADAY_HOME" in os.environ
    assert Path(os.environ["FARADAY_HOME"]).is_relative_to(tmp_path)

"""Tests for the unit backend seam in faraday_ops.units."""
import sys
from unittest.mock import patch

import faraday_ops.units as units


def test_the_backend_follows_the_platform(monkeypatch):
    """With FARADAY_UNIT_BACKEND unset, the platform decides."""
    monkeypatch.delenv("FARADAY_UNIT_BACKEND", raising=False)

    with patch.object(sys, "platform", "darwin"):
        assert units._use_launchd() is True

    with patch.object(sys, "platform", "linux"):
        assert units._use_launchd() is False


def test_the_env_var_wins(monkeypatch):
    """FARADAY_UNIT_BACKEND overrides the platform."""
    monkeypatch.setenv("FARADAY_UNIT_BACKEND", "systemd")
    with patch.object(sys, "platform", "darwin"):
        assert units._use_launchd() is False

    monkeypatch.setenv("FARADAY_UNIT_BACKEND", "launchd")
    with patch.object(sys, "platform", "linux"):
        assert units._use_launchd() is True


def test_apply_dispatches_through_the_seam(monkeypatch, tmp_path):
    """units.apply calls the launchd backend when _use_launchd returns True."""
    calls = []

    def fake_apply(plists, agents_dir=None, run=False, only=None, runner=None):
        calls.append({"plists": plists, "agents_dir": agents_dir, "run": run, "only": only, "runner": runner})
        return units.ApplyReport()

    monkeypatch.setattr(units, "_use_launchd", lambda: True)
    monkeypatch.setattr("faraday_ops.launchd.apply", fake_apply)

    units.apply([], user_dir=tmp_path, run=False)

    assert len(calls) == 1
    assert calls[0]["plists"] == []
    assert calls[0]["agents_dir"] == tmp_path
    assert calls[0]["run"] is False
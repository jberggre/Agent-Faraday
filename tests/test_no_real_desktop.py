"""Tests for the FARADAY_NO_REAL_DESKTOP switch.

These tests run on Linux with no real Mac or Windows libraries. They prove that
the environment variable reaches every seam that opens a real screen, pointer or
keyboard, and that child processes inherit the switch.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops import desktop, desktop_macos, desktop_windows, desktop_x11
from faraday_ops.desktop import DesktopUnavailable


def test_the_suite_switches_real_desktop_access_off():
    """The autouse fixture in conftest.py sets the switch for every test."""
    assert os.environ.get("FARADAY_NO_REAL_DESKTOP") == "1"


def test_the_mac_library_seam_refuses():
    """desktop_macos._lib() raises DesktopUnavailable when the switch is on."""
    with pytest.raises(DesktopUnavailable) as exc_info:
        desktop_macos._lib("CoreGraphics")
    assert "FARADAY_NO_REAL_DESKTOP" in str(exc_info.value)


def test_the_windows_library_seam_refuses():
    """desktop_windows._dll() raises DesktopUnavailable when the switch is on."""
    with pytest.raises(DesktopUnavailable):
        desktop_windows._dll("user32")


def test_the_x11_seams_refuse():
    """desktop._display() and desktop._xtest() both refuse when the switch is on."""
    with pytest.raises(DesktopUnavailable):
        with desktop._display():
            pass
    with pytest.raises(DesktopUnavailable):
        desktop._xtest(object())


def test_mac_and_windows_capture_refuse(tmp_path):
    """MacBackend().capture() and WindowsBackend().capture() refuse and write no file."""
    mac_path = tmp_path / "a.png"
    win_path = tmp_path / "b.png"
    with pytest.raises(DesktopUnavailable):
        desktop_macos.MacBackend().capture(mac_path, None)
    with pytest.raises(DesktopUnavailable):
        desktop_windows.WindowsBackend().capture(win_path, None)
    assert not mac_path.exists()
    assert not win_path.exists()


def test_x11_capture_refuses_without_running_scrot(tmp_path, monkeypatch):
    """X11Backend().capture() refuses before it looks up or runs scrot."""
    def fail_if_called(*args, **kwargs):
        raise AssertionError("subprocess.run was called; the switch should have refused first")

    monkeypatch.setattr(subprocess, "run", fail_if_called)
    with pytest.raises(DesktopUnavailable):
        desktop_x11.X11Backend().capture(tmp_path / "c.png", None)


def test_a_child_process_inherits_the_switch():
    """A subprocess started by a test inherits FARADAY_NO_REAL_DESKTOP=1."""
    repo_root = Path(__file__).parent.parent
    result = subprocess.run(
        [sys.executable, "-c", "from faraday_ops import desktop_macos; desktop_macos._lib('CoreGraphics')"],
        capture_output=True,
        text=True,
        cwd=repo_root,
    )
    assert result.returncode != 0
    assert "FARADAY_NO_REAL_DESKTOP" in result.stderr


def test_without_the_switch_the_seam_is_not_what_refuses(monkeypatch):
    """When the switch is off, _lib() raises OSError (the library is missing), not DesktopUnavailable."""
    monkeypatch.delenv("FARADAY_NO_REAL_DESKTOP")
    with pytest.raises(OSError):
        desktop_macos._lib("NoSuchFramework")
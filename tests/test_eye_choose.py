"""Backend choice: every branch with injected probes, no display needed."""

from __future__ import annotations

import pytest

from faraday_ops.eye.choose import choose


class FakeProbes:
    def __init__(self, x11=None, kitty=False, macos=False, hwnd=None):
        self.x11, self.kitty, self.macos, self.hwnd = x11, kitty, macos, hwnd

    def x11_terminal_window(self):
        return self.x11

    def kitty_graphics(self):
        return self.kitty

    def macos_ok(self):
        return self.macos

    def windows_terminal_hwnd(self):
        return self.hwnd


def test_x11_with_a_window_is_underlay():
    got = choose({"DISPLAY": ":0"}, "linux", FakeProbes(x11=0x4200007))
    assert got.backend == "underlay"
    assert "X11" in got.reason


def test_x11_without_a_window_falls_to_image_then_cells():
    assert choose({"DISPLAY": ":0"}, "linux", FakeProbes(kitty=True)).backend == "image"
    got = choose({"DISPLAY": ":0"}, "linux", FakeProbes())
    assert got.backend == "cells"
    assert "X11" in got.reason


def test_wayland_with_kitty_graphics_is_image_and_says_wayland():
    got = choose({"WAYLAND_DISPLAY": "wayland-0"}, "linux", FakeProbes(kitty=True))
    assert got.backend == "image"
    assert "Wayland" in got.reason


def test_wayland_without_kitty_is_cells():
    got = choose({"WAYLAND_DISPLAY": "wayland-0"}, "linux", FakeProbes())
    assert got.backend == "cells"
    assert "Wayland" in got.reason


@pytest.mark.parametrize("var", ["SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"])
def test_ssh_is_always_cells(var):
    env = {var: "1.2.3.4 22", "DISPLAY": ":0"}
    got = choose(env, "linux", FakeProbes(x11=7, kitty=True))
    assert got.backend == "cells"
    assert "SSH" in got.reason


def test_windows_with_a_hwnd_is_underlay():
    assert choose({}, "win32", FakeProbes(hwnd=0x1F0)).backend == "underlay"


def test_windows_without_a_hwnd_is_not_underlay():
    assert choose({}, "win32", FakeProbes()).backend == "cells"


def test_macos_ok_is_underlay_and_otherwise_image_or_cells():
    assert choose({}, "darwin", FakeProbes(macos=True)).backend == "underlay"
    assert choose({}, "darwin", FakeProbes(kitty=True)).backend == "image"
    assert choose({}, "darwin", FakeProbes()).backend == "cells"


def test_no_display_is_cells():
    got = choose({}, "linux", FakeProbes(x11=9))
    assert got.backend == "cells"
    assert "no display" in got.reason


def test_a_named_backend_is_honoured_without_probing():
    class Boom(FakeProbes):
        def x11_terminal_window(self):
            raise AssertionError("must not probe")

    for name in ("underlay", "image", "cells"):
        assert choose({"DISPLAY": ":0"}, "linux", Boom(), name).backend == name


def test_off_does_no_process_work():
    class Boom(FakeProbes):
        def kitty_graphics(self):
            raise AssertionError("must not probe")

    got = choose({"DISPLAY": ":0"}, "linux", Boom(), "off")
    assert got.backend == "off"


def test_auto_skips_a_backend_that_is_not_built_yet():
    probes = FakeProbes(x11=0x42, kitty=True)
    env = {"DISPLAY": ":0"}
    got = choose(env, "linux", probes, available=lambda name: name == "cells")
    assert got.backend == "cells"
    assert "underlay not built yet" in got.reason
    # image is skipped the same way when it is the one that would be chosen
    got = choose({"DISPLAY": ":0"}, "linux", FakeProbes(kitty=True), available=lambda n: False)
    assert got.backend == "cells" and "image not built yet" in got.reason
    # a built one is still chosen
    assert choose(env, "linux", probes, available=lambda n: True).backend == "underlay"
    # an explicit request for an unbuilt backend does not spawn a dead process either
    got = choose(env, "linux", probes, "underlay", available=lambda n: False)
    assert got.backend == "cells" and "not built yet" in got.reason

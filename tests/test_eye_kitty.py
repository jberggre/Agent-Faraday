"""The kitty graphics layer: protocol bytes, the glyph atlas and the backend.

No kitty, Ghostty or WezTerm is needed: the terminal is a byte buffer.
"""
from __future__ import annotations

import base64
import io
import re
import time

import numpy as np
import pytest

from faraday_ops.eye import kitty, launch
from faraday_ops.eye import run as eye_run
from faraday_ops.eye.choose import choose
from faraday_ops.eye.kitty import KittyImage, encode_frame, supports_kitty_graphics


def _escapes(data: bytes) -> list[tuple[str, bytes]]:
    found = re.findall(rb"\x1b_G([^;\x1b]*)(?:;([^\x1b]*))?\x1b\\", data)
    return [(c.decode(), p) for c, p in found]


# -- encode_frame -------------------------------------------------------------


def test_a_small_frame_is_one_chunk_with_m0_and_sits_under_the_text():
    w, h = 4, 2
    out = encode_frame(bytes(range(32)), w, h, 77)
    (control, payload), = _escapes(out)
    keys = dict(kv.split("=") for kv in control.split(","))
    assert keys["a"] == "T" and keys["f"] == "32" and keys["q"] == "2"
    assert (keys["s"], keys["v"], keys["i"]) == ("4", "2", "77")
    assert int(keys["z"]) < 0  # drawn under the text
    assert keys["m"] == "0"
    assert base64.b64decode(payload) == bytes(range(32))


def test_a_large_frame_is_split_into_4096_byte_chunks_with_m1_then_m0():
    raw = bytes(range(256)) * 100  # 25600 bytes -> 34134 base64 bytes
    out = encode_frame(raw, 80, 80, 5)
    parts = _escapes(out)
    assert len(parts) == -(-len(base64.b64encode(raw)) // 4096)
    assert all(len(p) <= 4096 for _, p in parts)
    assert all(len(p) == 4096 for _, p in parts[:-1])
    flags = [c.split(",")[-1] for c, _ in parts]
    assert flags[:-1] == ["m=1"] * (len(parts) - 1) and flags[-1] == "m=0"
    assert parts[0][0].startswith("a=T,") and "a=T" not in parts[1][0]  # keys only once
    assert base64.b64decode(b"".join(p for _, p in parts)) == raw


def test_compression_is_flagged_and_round_trips():
    import zlib

    raw = bytes(10000)
    (control, payload), = _escapes(encode_frame(raw, 50, 50, 1, compress=True))
    assert "o=z" in control.split(",")
    assert zlib.decompress(base64.b64decode(payload)) == raw


# -- supports_kitty_graphics ----------------------------------------------------


def test_an_ok_reply_means_supported_and_the_query_has_a_200_ms_timeout():
    seen = {}

    def query(data, timeout):
        seen["data"], seen["timeout"] = data, timeout
        return b"\x1b_Gi=31;OK\x1b\\\x1b[?62c"

    assert supports_kitty_graphics(query) is True
    assert seen["timeout"] == pytest.approx(0.2)
    assert b"a=q" in seen["data"] and seen["data"].endswith(b"\x1b[c")


def test_a_timeout_or_a_terminal_without_graphics_is_false():
    assert supports_kitty_graphics(lambda d, t: b"") is False
    assert supports_kitty_graphics(lambda d, t: b"\x1b[?62;4c") is False  # only the DA answer
    assert supports_kitty_graphics(lambda d, t: b"\x1b_Gi=31;ENOTSUPPORTED\x1b\\") is False

    def boom(d, t):
        raise OSError("no tty")

    assert supports_kitty_graphics(boom) is False


# -- the atlas --------------------------------------------------------------------


def _grid(cols=10, rows=4):
    ramp = np.array(list(kitty.RAMP))
    glyphs = ramp[np.arange(cols * rows) % len(ramp)].reshape(rows, cols).astype("<U1")
    colours = np.zeros((rows, cols, 3), dtype=np.uint8)
    colours[...] = (10, 200, 90)
    return glyphs, colours


def test_the_atlas_has_a_blank_tile_and_inked_tiles_and_is_cached():
    tiles = kitty.atlas(8, 16)
    assert tiles.shape == (len(kitty.RAMP), 16, 8)
    assert tiles[0].max() == 0
    assert all(tiles[i].max() > 0 for i in range(1, len(kitty.RAMP)))
    assert kitty.atlas(8, 16) is tiles


def test_rasterise_tints_ink_and_leaves_blanks_transparent():
    glyphs = np.array([[" ", "@"]], dtype="<U1")
    colours = np.array([[[1, 2, 3], [250, 100, 50]]], dtype=np.uint8)
    frame = kitty.rasterise(glyphs, colours, 8, 16)
    assert frame.shape == (16, 16, 4) and frame.dtype == np.uint8
    assert frame[:, :8, 3].max() == 0  # blank cell: fully transparent
    right = frame[:, 8:]
    assert right[..., 3].max() > 200
    assert (right[..., :3] == (250, 100, 50)).all()


def test_a_10_by_4_frame_rasterises_in_under_15_ms():
    glyphs, colours = _grid()
    kitty.rasterise(glyphs, colours, 8, 16)  # builds the atlas
    best = min(_timed(lambda: kitty.rasterise(glyphs, colours, 8, 16)) for _ in range(10))
    assert best < 0.015


def _timed(fn):
    began = time.perf_counter()
    fn()
    return time.perf_counter() - began


# -- the backend ---------------------------------------------------------------------


class _Out(io.BytesIO):
    pass


@pytest.fixture
def terminal(monkeypatch):
    monkeypatch.setattr(kitty.os, "isatty", lambda fd: True)
    monkeypatch.setattr(kitty, "cell_pixels", lambda fd: (6, 12))
    monkeypatch.setattr(KittyImage, "_quiet_input", lambda self: None)
    monkeypatch.setattr(kitty.atexit, "register", lambda fn: fn)
    out = _Out()
    return KittyImage(out=out, fd=1), out


def test_it_refuses_a_pipe(monkeypatch):
    monkeypatch.setattr(kitty.os, "isatty", lambda fd: False)
    backend = KittyImage(out=_Out(), fd=1)
    assert backend.start(80, 24) is False and not backend.visible()


def test_start_draw_and_close_leave_the_terminal_as_it_was(terminal):
    backend, out = terminal
    assert backend.start(10, 4) and backend.visible()
    assert b"\x1b[?1049h" in out.getvalue() and b"\x1b[?25l" in out.getvalue()
    out.seek(0), out.truncate()
    backend.draw(*_grid())
    sent = _escapes(out.getvalue())
    control = sent[0][0]
    assert "a=T" in control and "c=10,r=4" in control and "s=60" in control and "v=48" in control
    assert "z=-1073741824" in control
    out.seek(0), out.truncate()
    backend.close()
    data = out.getvalue()
    assert b"a=d,d=I" in data  # the image is deleted
    assert data.endswith(b"\x1b[?25h\x1b[?1049l")  # cursor back, main screen back
    assert not backend.visible()
    out.seek(0), out.truncate()
    backend.close()
    assert out.getvalue() == b""  # idempotent


def test_a_resize_deletes_the_old_image_and_sends_one_at_the_new_size(terminal):
    backend, out = terminal
    backend.start(10, 4)
    backend.draw(*_grid(10, 4))
    out.seek(0), out.truncate()
    backend.draw(*_grid(12, 5))
    data = out.getvalue()
    assert data.index(b"a=d,d=I") < data.index(b"a=T")
    assert b"s=72,v=60" in data and b"c=12,r=5" in data
    out.seek(0), out.truncate()
    backend.draw(*_grid(12, 5))  # same size again: no delete
    assert b"a=d" not in out.getvalue()


def test_a_dead_terminal_stops_the_backend_without_raising(terminal):
    backend, out = terminal
    backend.start(10, 4)

    class Broken(io.BytesIO):
        def write(self, _data):
            raise BrokenPipeError

    backend._out = Broken()
    backend.draw(*_grid())
    assert not backend.visible()


def test_cell_pixels_falls_back_to_8_by_16(monkeypatch):
    assert kitty.cell_pixels(-1) == (8, 16)


# -- choosing and launching ------------------------------------------------------------


class _Probes:
    def __init__(self, kitty_ok=True):
        self.kitty_ok = kitty_ok

    def x11_terminal_window(self):
        return None

    def kitty_graphics(self):
        return self.kitty_ok

    def macos_ok(self):
        return False

    def windows_terminal_hwnd(self):
        return None


def test_the_image_backend_resolves_through_the_registry():
    assert eye_run.factory_for("image") is kitty.create
    assert isinstance(kitty.create(), KittyImage)


def test_standalone_eye_may_choose_the_image_backend():
    got = choose({}, "linux", _Probes(), available=lambda n: eye_run.factory_for(n) is not None)
    assert got.backend == "image"


@pytest.mark.parametrize("backend", ["auto", "image"])
def test_the_console_never_spawns_an_image_child(backend):
    def popen(*a, **k):
        raise AssertionError("must not spawn")

    cfg = {"eye": {"enabled": True, "backend": backend}}
    handle = launch.start(cfg, env={}, platform="linux", probes=_Probes(), popen=popen)
    assert (handle.backend, handle.proc) == ("cells", None)
    assert handle.reason == "image layer under the console is planned"


# -- the real probe -----------------------------------------------------------------------


def _tty(monkeypatch, value):
    class Stdout:
        def isatty(self):
            return value

    monkeypatch.setattr(eye_run.sys, "stdout", Stdout())


def test_the_probe_queries_a_graphics_terminal_on_a_tty(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-kitty")
    _tty(monkeypatch, True)
    monkeypatch.setattr(kitty, "supports_kitty_graphics", lambda query: query is kitty.tty_query and False)
    assert eye_run.RealProbes().kitty_graphics() is False  # the answer, not the env guess


def test_the_probe_never_queries_other_terminals_or_when_told_not_to(monkeypatch):
    def fail(query):
        raise AssertionError("must not query")

    monkeypatch.setattr(kitty, "supports_kitty_graphics", fail)
    _tty(monkeypatch, True)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    assert eye_run.RealProbes().kitty_graphics() is False
    monkeypatch.setenv("TERM", "xterm-kitty")
    assert eye_run.RealProbes(query=False).kitty_graphics() is True
    _tty(monkeypatch, False)
    assert eye_run.RealProbes().kitty_graphics() is True  # no tty: the env guess stands


# -- fix round 1: frame cost and focus -----------------------------------------------


def _sent_size(data: bytes) -> tuple[int, int]:
    keys = dict(kv.split("=") for kv in _escapes(data)[0][0].split(","))
    return int(keys["s"]), int(keys["v"])


def test_a_200_by_50_grid_with_10_by_20_px_cells_is_sent_under_the_pixel_cap(monkeypatch):
    monkeypatch.setattr(kitty.os, "isatty", lambda fd: True)
    monkeypatch.setattr(kitty, "cell_pixels", lambda fd: (10, 20))
    monkeypatch.setattr(KittyImage, "_quiet_input", lambda self: None)
    monkeypatch.setattr(kitty.atexit, "register", lambda fn: fn)
    out = _Out()
    backend = KittyImage(out=out, fd=1)
    backend.start(200, 50)
    out.seek(0), out.truncate()
    backend.draw(*_grid(200, 50))
    w, h = _sent_size(out.getvalue())
    assert w * h <= kitty.MAX_PIXELS
    assert w >= 200 and h >= 50  # at least one pixel per cell
    assert b"c=200,r=50" in out.getvalue()  # the placement stretches it back


def test_an_unchanged_frame_is_not_sent_again(terminal):
    backend, out = terminal
    backend.start(10, 4)
    backend.draw(*_grid())
    out.seek(0), out.truncate()
    backend.draw(*_grid())
    assert out.getvalue() == b""
    glyphs, colours = _grid()
    colours[0, 0] = (1, 2, 3)
    backend.draw(glyphs, colours)
    assert b"a=T" in out.getvalue()


def test_a_frame_is_compressed_once(terminal, monkeypatch):
    import zlib

    calls = []
    real = zlib.compress
    monkeypatch.setattr(kitty.zlib, "compress", lambda *a: calls.append(1) or real(*a))
    backend, out = terminal
    backend.start(10, 4)
    backend.draw(*_grid())
    assert len(calls) == 1


def test_focus_reports_are_parsed_and_the_last_one_wins():
    assert kitty.parse_focus(b"\x1b[O", True) is False
    assert kitty.parse_focus(b"\x1b[I", False) is True
    assert kitty.parse_focus(b"x\x1b[Oyy\x1b[I\x1b[O", True) is False
    assert kitty.parse_focus(b"abc", False) is False  # no report: unchanged


def test_focus_reporting_is_switched_on_and_off(terminal):
    backend, out = terminal
    backend.start(10, 4)
    assert b"\x1b[?1004h" in out.getvalue()
    out.seek(0), out.truncate()
    backend.close()
    assert b"\x1b[?1004l" in out.getvalue()


def test_an_unfocused_terminal_is_drawn_once_a_second(terminal):
    backend, out = terminal
    now = [100.0]
    backend._clock = lambda: now[0]
    replies = [b""]
    backend._read_input = lambda: replies.pop(0) if replies else b""
    backend.start(10, 4)
    assert backend.visible()
    backend.draw(*_grid())
    replies.append(b"\x1b[O")  # focus lost
    now[0] += 0.1
    assert not backend.visible()  # drawn 0.1 s ago: wait
    now[0] += 0.5
    assert not backend.visible()
    now[0] += 0.5
    assert backend.visible()  # a second has passed
    backend.draw(*_grid(10, 4))
    now[0] += 0.1
    assert not backend.visible()
    replies.append(b"\x1b[I")  # focus back
    assert backend.visible()


@pytest.mark.parametrize(("argv", "expected"), [([], 10.0), (["--fps", "14"], 14.0)])
def test_the_image_backend_defaults_to_10_fps_unless_asked(monkeypatch, argv, expected):
    import argparse
    import threading

    seen = {}
    monkeypatch.setattr(eye_run, "loop", lambda *a, **k: seen.update(fps=k["fps"]) or 0)
    monkeypatch.setattr(eye_run, "_install_signals", lambda stop: None)
    monkeypatch.setattr(eye_run, "reduced_motion_preference", lambda: False)
    monkeypatch.setattr(eye_run.PulseListener, "start", lambda self: True)

    class Fake:
        def start(self, c, r):
            return True

        def size(self):
            return 10, 4

        def close(self):
            pass

    eye_run.register("image", Fake)
    try:
        parser = argparse.ArgumentParser()
        eye_run.add_arguments(parser)
        args = parser.parse_args(["--backend", "image", *argv])
        eye_run.run({"eye": {"fps": 15}}, args, env={}, platform="linux",
                    probes=_Probes(), stop=threading.Event())
    finally:
        eye_run._REGISTRY.pop("image", None)
    assert seen["fps"] == expected

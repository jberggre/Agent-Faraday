"""The X11 underlay: finding the terminal's window, following it, and drawing.

None of these need a display: the window search takes a fake process tree, and
the geometry tests feed fake X events to a backend that was never started.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

X = pytest.importorskip("Xlib.X")

from faraday_ops.eye import x11  # noqa: E402

# A desktop: systemd(1) > gnome-shell(900) > terminal(1000) > bash(1001) > eye(1002),
# plus an unrelated editor (2000) whose window is also on screen.
TREE = {1002: 1001, 1001: 1000, 1000: 900, 900: 1, 2000: 900}


def parent_of(pid: int) -> int | None:
    return TREE.get(pid)


def test_the_terminal_window_is_found_through_the_shell():
    windows = [(0x500001, 2000), (0x300004, 1000)]
    assert x11.find_terminal_window(1002, windows, parent_of=parent_of) == 0x300004


def test_an_unrelated_window_is_never_picked():
    windows = [(0x500001, 2000), (0x600001, 0), (0x700001, 4242)]
    assert x11.find_terminal_window(1002, windows, parent_of=parent_of) is None


def test_a_missing_terminal_returns_none():
    assert x11.find_terminal_window(1002, [], parent_of=parent_of) is None
    assert x11.find_terminal_window(31337, [(0x300004, 1000)], parent_of=parent_of) is None


def test_the_nearest_ancestor_wins():
    # gnome-shell (900) owning a window must not beat the terminal itself.
    windows = [(0x100001, 900), (0x300004, 1000)]
    assert x11.find_terminal_window(1002, windows, parent_of=parent_of) == 0x300004


def test_a_terminal_server_with_many_windows_prefers_the_given_one():
    # gnome-terminal-server owns every terminal window; the active one is ours.
    windows = [(0x300004, 1000), (0x300099, 1000)]
    assert x11.find_terminal_window(1002, windows, parent_of=parent_of, prefer=0x300099) == 0x300099
    assert x11.find_terminal_window(1002, windows, parent_of=parent_of, prefer=0x123) == 0x300004


def test_a_process_loop_does_not_hang():
    loop = {10: 11, 11: 10}
    assert x11.find_terminal_window(10, [(0x1, 99)], parent_of=loop.get) is None


def test_parent_pid_reads_proc_for_this_process():
    import os

    assert x11.parent_pid(os.getpid()) == os.getppid()
    assert x11.parent_pid(-5) is None


def test_parent_pid_asks_ps_where_there_is_no_proc(monkeypatch):
    """macOS has no /proc; XQuartz still sets DISPLAY, so the X11 eye walks parents with ps there."""
    import os

    def no_proc(*args, **kwargs):
        raise FileNotFoundError("/proc")

    monkeypatch.setattr(x11, "open", no_proc, raising=False)
    assert x11.parent_pid(os.getpid()) == os.getppid()


def _configure(x, y, w, h, *, synthetic=True):
    return SimpleNamespace(type=X.ConfigureNotify, x=x, y=y, width=w, height=h,
                           send_event=synthetic)


TERM, EYE = 0x300004, 0x900001


def _eye():
    """A backend that was never started, but whose window is listed directly
    below the terminal (what the guard requires before anything is shown)."""
    eye = x11.X11Underlay(TERM)
    eye._xid = EYE
    eye._stacking = [0x111, EYE, TERM]
    return eye


def test_geometry_follows():
    eye = x11.X11Underlay(0x300004)
    eye._on_terminal_moved(_configure(100, 50, 800, 600))
    assert eye.target == (100, 50, 800, 600)
    eye._on_terminal_moved(_configure(140, 70, 1024, 700))
    assert eye.target == (140, 70, 1024, 700)
    # A real (non-synthetic) event is parent-relative; the origin is asked of the server.
    eye._origin = lambda: (300, 200)
    eye._on_terminal_moved(_configure(0, 0, 640, 480, synthetic=False))
    assert eye.target == (300, 200, 640, 480)
    assert eye.size() == (640 // x11.CELL_W, 480 // x11.CELL_H)


def test_client_side_shadows_are_left_out_of_the_geometry():
    eye = x11.X11Underlay(0x300004)
    eye._extents = (10, 12, 8, 14)  # left, right, top, bottom
    eye._on_terminal_moved(_configure(100, 50, 822, 622))
    assert eye.target == (110, 58, 800, 600)


def test_unmap_hides_and_map_shows():
    eye = _eye()
    eye._on_terminal_moved(_configure(0, 0, 800, 600))
    assert eye.visible()
    eye.handle(SimpleNamespace(type=X.UnmapNotify))
    assert not eye.visible()
    eye.handle(SimpleNamespace(type=X.MapNotify))
    assert eye.visible()


def test_minimised_is_not_visible():
    eye = _eye()
    eye._on_terminal_moved(_configure(0, 0, 800, 600))
    eye._set_hidden(True)
    assert not eye.visible()
    eye._set_hidden(False)
    assert eye.visible()


def test_destroying_the_terminal_ends_the_eye():
    eye = _eye()
    eye._on_terminal_moved(_configure(0, 0, 800, 600))
    assert eye.alive()
    eye.handle(SimpleNamespace(type=X.DestroyNotify))
    assert not eye.alive() and not eye.visible()


def test_a_tiny_terminal_still_has_a_one_cell_grid():
    eye = x11.X11Underlay(0x300004)
    eye._on_terminal_moved(_configure(0, 0, 2, 2))
    assert eye.size() == (1, 1)


def test_the_atlas_frame_colours_lit_cells_and_leaves_spaces_dark():
    pytest.importorskip("cairo")
    if not x11.gtk_available():
        pytest.skip("GTK 3 / pycairo are not importable here")
    painter = x11.FramePainter()
    glyphs = np.array([["@", " "], [" ", "#"]], dtype="<U1")
    colours = np.zeros((2, 2, 3), dtype=np.uint8)
    colours[0, 0] = (255, 0, 0)
    colours[1, 1] = (0, 0, 255)
    pixels = painter.paint(glyphs, colours)  # rows*CELL_H x cols*CELL_W x 4, RGBA
    assert pixels.shape == (2 * x11.CELL_H, 2 * x11.CELL_W, 4)
    h, w = x11.CELL_H, x11.CELL_W
    first = pixels[:h, :w].astype(int)
    last = pixels[h:, w:].astype(int)
    blank = pixels[:h, w:].astype(int)
    bg = x11.BACKGROUND
    assert first[..., 0].max() > 150 and first[..., 2].max() <= bg[2] + 1  # red, no blue
    assert last[..., 2].max() > 150 and last[..., 0].max() <= bg[0] + 1  # blue, no red
    assert (blank[..., :3] == bg).all() and (pixels[..., 3] == 255).all()


def test_create_without_a_terminal_window_gives_a_backend_that_will_not_start(monkeypatch):
    monkeypatch.setattr(x11, "terminal_window", lambda parent_pid=None: None)
    backend = x11.create()
    assert backend.start(80, 24) is False
    backend.close()  # harmless


def test_the_registry_finds_the_underlay():
    from faraday_ops.eye import run as eye_run

    assert eye_run.factory_for("underlay") is not None


# -- only ever under a terminal ------------------------------------------------


@pytest.mark.parametrize("cls", [
    ("gnome-terminal-server", "Gnome-terminal"), ("kgx", "Kgx"), ("org.gnome.Ptyxis", "Ptyxis"),
    ("kitty", "kitty"), ("Alacritty", "Alacritty"), ("org.wezfurlong.wezterm", "org.wezfurlong.wezterm"),
    ("ghostty", "com.mitchellh.ghostty"), ("xterm", "XTerm"), ("konsole", "konsole"),
    ("tilix", "Tilix"), ("terminator", "Terminator"), ("xfce4-terminal", "Xfce4-terminal"),
    ("urxvt", "URxvt"),
])
def test_known_terminals_are_terminals(cls):
    assert x11.looks_like_terminal(cls, None)


@pytest.mark.parametrize("cls", [
    ("com.anthropic.claude", "com.anthropic.Claude"), ("code", "Code"),
    ("google-chrome", "Google-chrome"), ("telegram-desktop", "TelegramDesktop"), None,
])
def test_apps_are_not_terminals(cls):
    assert not x11.looks_like_terminal(cls, None)
    assert not x11.looks_like_terminal(cls, 0xFFFFFFFF)  # fully opaque says nothing


def test_an_unknown_window_made_translucent_counts_as_a_terminal():
    assert x11.looks_like_terminal(("myterm", "MyTerm"), 0x9FFFFFFF)


def test_an_app_ancestor_window_is_refused_and_the_search_stops_there():
    # The eye run from an editor (1000) that was itself started from a terminal
    # (900): the editor is the nearest window owner, so there is no underlay.
    windows = [(0x500001, 1000), (0x100001, 900)]
    assert x11.find_terminal_window(1002, windows, parent_of=parent_of,
                                    is_terminal=lambda w: w == 0x100001) is None
    assert x11.find_terminal_window(1002, windows, parent_of=parent_of,
                                    is_terminal=lambda w: True) == 0x500001


def test_the_doctor_reason_names_the_refused_window():
    from faraday_ops.eye.choose import underlay_check

    class Probes:
        def x11_terminal_window(self):
            return None

        def x11_why(self):
            return "the nearest window is com.anthropic.claude, not a terminal"

    ok, why = underlay_check({"DISPLAY": ":1"}, "linux", Probes())
    assert not ok and "com.anthropic.claude" in why


# -- never drawn over the terminal's text ----------------------------------------


def test_hidden_until_directly_below_the_terminal():
    eye = _eye()
    eye._on_terminal_moved(_configure(0, 0, 800, 600))
    assert eye.visible()
    for stacking in ([EYE, TERM], [0x111, EYE, TERM, 0x222]):
        eye._stacking = stacking
        assert eye.visible()
    for stacking in ([TERM, EYE], [EYE, 0x111, TERM], [TERM], []):
        eye._stacking = stacking  # above it, something in between, or not listed yet
        assert not eye.visible(), stacking


# -- incremental painting ------------------------------------------------------------


def _painter():
    if not x11.gtk_available():
        pytest.skip("pycairo is not importable here")
    return x11.FramePainter()


def test_an_incremental_frame_matches_a_fresh_one():
    from ui.cli_hud.helix import HelixField

    field = HelixField(40, 16)
    field.step(0.1)
    g1, c1 = field.cells()
    for _ in range(5):
        field.step(0.1)
    g2, c2 = field.cells()
    assert (g1 != g2).any()
    incremental = _painter()
    incremental.paint(g1, c1, 210, 150)
    assert np.array_equal(incremental.paint(g2, c2, 210, 150), _painter().paint(g2, c2, 210, 150))


def test_only_cells_whose_glyph_changed_are_rewritten():
    painter = _painter()
    glyphs = np.full((3, 4), "#", dtype="<U1")
    colours = np.full((3, 4, 3), 120, dtype=np.uint8)
    painter.paint(glyphs, colours)
    h, w = x11.CELL_H, x11.CELL_W
    painter._mask_buf[:h, :w] = 0  # scribble on cell (0, 0)
    glyphs[2, 3] = "@"
    painter.paint(glyphs, colours)
    assert (painter._mask_buf[:h, :w] == 0).all()  # unchanged glyph: not rewritten
    assert (painter._mask_cells[2, :, 3, :] == painter._tiles[x11.GLYPHS.index("@")]).all()
    painter.invalidate()
    painter.paint(glyphs, colours)
    assert (painter._mask_buf[:h, :w] > 0).any()  # a full rebuild restores it


def test_a_painted_frame_becomes_a_pixbuf():
    painter = _painter()
    glyphs = np.full((3, 4), "#", dtype="<U1")
    frame = painter.paint(glyphs, np.full((3, 4, 3), 200, dtype=np.uint8), 30, 40)
    pixbuf = x11.pixbuf_of(frame)
    assert (pixbuf.get_width(), pixbuf.get_height(), pixbuf.get_n_channels()) == (30, 40, 4)
    assert pixbuf.get_pixels() == frame.tobytes()


def test_bgrx_frames_can_be_drawn_into_a_given_buffer():
    if not x11.gtk_available():
        pytest.skip("pycairo is not importable here")
    painter = x11.FramePainter(rgba=False)
    glyphs = np.array([["@", " "]], dtype="<U1")
    colours = np.array([[(255, 0, 0), (0, 0, 0)]], dtype=np.uint8)
    h, w = x11.CELL_H, 2 * x11.CELL_W
    shared = np.zeros((h, w * 4 + 24), dtype=np.uint8)  # padded rows, like an XImage
    frame = painter.paint(glyphs, colours, out=shared)
    assert np.shares_memory(frame, shared) and frame.shape == (h, w, 4)
    cell = frame[:, : x11.CELL_W].astype(int)
    assert cell[..., 2].max() > 150 and cell[..., 0].max() <= x11.BACKGROUND[2] + 1  # B, G, R order
    assert tuple(frame[0, -1, :3]) == x11.BACKGROUND[::-1]


def test_cloaking_waits_for_the_server_before_the_window_maps():
    """GDK maps on its own connection; the empty shape must be processed first,
    so the cloak syncs rather than merely flushes."""
    calls: list[str] = []
    window = SimpleNamespace(
        shape_rectangles=lambda *a: calls.append("shape_empty"),
        shape_mask=lambda *a: calls.append("shape_full"),
    )
    disp = SimpleNamespace(
        has_extension=lambda name: name == "SHAPE",
        create_resource_object=lambda kind, xid: window,
        flush=lambda: calls.append("flush"),
        sync=lambda: calls.append("sync"),
    )
    eye = x11.X11Underlay(0x300004)
    eye._disp, eye._xid = disp, 0x400001
    eye._cloak(True)
    assert calls == ["shape_empty", "sync"]
    eye._disp = None  # never started: nothing to close


def test_a_transparent_frame_clears_the_field_so_the_desktop_shows_through():
    if not x11.gtk_available():
        pytest.skip("pycairo is not importable here")
    painter = x11.FramePainter(rgba=False, transparent=True)
    glyphs = np.array([["@", " "]], dtype="<U1")
    colours = np.array([[(255, 120, 0), (0, 0, 0)]], dtype=np.uint8)
    frame = painter.paint(glyphs, colours)
    blank = frame[:, x11.CELL_W :]
    assert (blank == 0).all(), "a blank cell must be fully clear, not the eye's sky"
    lit = frame[:, : x11.CELL_W]
    assert lit[..., 3].max() > 150, "the glyph itself stays opaque"
    # Straight alpha for the pixbuf: a lit pixel keeps the colour it was given.
    straight = x11.straight_alpha(frame)
    solid = straight[..., 3] > 120  # a 5x9 glyph is thin and anti-aliased
    assert solid.any()
    red, green, blue = (straight[solid][:, i].astype(int) for i in range(3))
    assert red.min() >= 235 and abs(int(green.mean()) - 120) <= 12 and blue.max() == 0


def test_straight_alpha_unpremultiplies_and_leaves_clear_pixels_clear():
    frame = np.zeros((1, 3, 4), dtype=np.uint8)
    frame[0, 0] = (0, 0, 100, 200)  # premultiplied B, G, R, A: red 100/200
    frame[0, 1] = (10, 20, 30, 255)  # opaque: B, G, R unchanged
    out = x11.straight_alpha(frame)
    assert tuple(out[0, 0]) == (127, 0, 0, 200)
    assert tuple(out[0, 1]) == (30, 20, 10, 255)
    assert tuple(out[0, 2]) == (0, 0, 0, 0)


def test_underlay_rgba_window_keeps_gtk_background_clear_enabled_and_marks_dirty_on_resize():
    if not x11.gtk_available():
        pytest.skip("GTK 3 is not importable here")
    from gi.repository import Gtk

    # Importable is not enough: with no display (a sandbox, CI) GTK cannot open a window.
    if not Gtk.init_check()[0]:
        pytest.skip("GTK cannot open a display here")
    eye = x11.X11Underlay(0x300004)
    eye.target = (10, 20, 300, 200)
    try:
        eye._make_window()
        assert eye._win.get_app_paintable() is False
        eye._dirty_redraw = False
        eye._on_terminal_moved(_configure(10, 20, 420, 280))
        assert eye._dirty_redraw is True
        assert eye.target == (10, 20, 420, 280)
    finally:
        eye.close()


def test_restack_uses_above_intervening_window_when_below_terminal_fails():
    from Xlib import X

    sent: list[tuple[int, int, int]] = []
    root = SimpleNamespace(send_event=lambda msg, event_mask=0: sent.append(tuple(msg.data[1][:3])))
    disp = SimpleNamespace(flush=lambda: sent.append((-1, -1, -1)))
    eye = x11.X11Underlay(0x300004)
    eye._disp = disp
    eye._root = root
    eye._xid = 0x400001
    eye._shown = True
    eye._atoms = {"_NET_RESTACK_WINDOW": 999}

    # Another window (0x500002) sits between eye and terminal after click-back.
    eye._stacking = [0x400001, 0x500002, 0x300004]
    eye._restack()
    assert sent[0] == (2, 0x500002, X.Above)

    # Terminal is at the very bottom of stacking: fall back to Below terminal.
    sent.clear()
    eye._stacking = [0x300004, 0x400001]
    eye._restack()
    assert sent[0] == (2, 0x300004, X.Below)
    eye._disp = None


def test_pump_coalesces_configure_events_and_retries_stalled_restack():
    moved_to: list[tuple[int, int]] = []
    restacks: list[tuple[int, int, int]] = []
    stacking = [EYE, 0x500002, TERM]

    events = [
        SimpleNamespace(type=X.ConfigureNotify, window=SimpleNamespace(id=TERM), x=10, y=10, width=800, height=600, send_event=True),
        SimpleNamespace(type=X.ConfigureNotify, window=SimpleNamespace(id=TERM), x=40, y=50, width=800, height=600, send_event=True),
        SimpleNamespace(type=X.ConfigureNotify, window=SimpleNamespace(id=TERM), x=120, y=90, width=800, height=600, send_event=True),
    ]

    eye = x11.X11Underlay(TERM)
    eye._xid = EYE
    eye._shown = True
    eye._mapped = True
    eye._hidden = False
    eye._stacking = list(stacking)
    eye._atoms = {
        "_NET_CLIENT_LIST_STACKING": 100,
        "_NET_RESTACK_WINDOW": 101,
        "_NET_WM_STATE": 102,
        "_NET_WM_STATE_HIDDEN": 103,
        "_GTK_FRAME_EXTENTS": 104,
        "_NET_WM_DESKTOP": 105,
    }
    eye._win = SimpleNamespace(
        move=lambda x, y: moved_to.append((x, y)),
        resize=lambda *a: None,
        queue_draw=lambda: None,
    )
    eye._root = SimpleNamespace(
        id=1,
        send_event=lambda msg, event_mask=0: restacks.append(tuple(msg.data[1][:3])),
        get_full_property=lambda atom, kind: SimpleNamespace(value=list(stacking)) if atom == 100 else None,
    )
    eye._disp = SimpleNamespace(
        pending_events=lambda: len(events),
        next_event=lambda: events.pop(0),
        flush=lambda: None,
        sync=lambda: None,
        has_extension=lambda _name: False,
    )

    eye._pump()
    assert eye.target == (120, 90, 800, 600)
    assert moved_to == [(120, 90)]
    assert len(restacks) == 1

    # Simulate stalled stacking recovery after cooldown elapses with no new events.
    eye._last_restack_at = 0.0
    eye._pump()
    assert len(restacks) == 2
    eye._disp = None
    eye._win = None


def test_x11_underlay_suppresses_for_bare_mode_and_restores_on_persona():
    import threading
    from faraday_ops.eye import run as eye_run

    eye = x11.X11Underlay(TERM)
    shown_calls: list[str] = []
    cloaks: list[bool] = []
    eye._mapped = True
    eye._hidden = False
    eye._gone = False
    eye._shown = True
    eye._stacking = [EYE, TERM]
    eye._xid = EYE
    eye.target = (0, 0, 800, 600)
    eye._win = SimpleNamespace(
        hide=lambda: shown_calls.append("hide"),
        show=lambda: shown_calls.append("show"),
        realize=lambda: None,
        move=lambda *a: None,
        resize=lambda *a: None,
    )
    eye._cloak = lambda flag: cloaks.append(flag)  # type: ignore[method-assign]
    eye._pump = lambda: None  # type: ignore[method-assign]
    eye._pump_gtk = lambda: None  # type: ignore[method-assign]
    eye._follow_desktop = lambda: None  # type: ignore[method-assign]
    eye._restack = lambda: None  # type: ignore[method-assign]
    eye._pass_clicks_through = lambda: None  # type: ignore[method-assign]

    assert eye.visible() is True
    eye.set_suppressed(True)
    assert eye.visible() is False
    assert eye._shown is False
    assert "hide" in shown_calls
    assert True in cloaks

    eye.set_suppressed(False)
    assert eye._shown is True
    assert eye.visible() is True
    assert "show" in shown_calls

    # Verify eye_run.loop forwards persona='bare' -> set_suppressed(True) and back.
    suppressed: list[bool] = []
    personas = iter(["bare", "sparky", "sparky"])

    class StubBackend:
        def start(self, cols, rows):
            return True

        def visible(self):
            return not (suppressed and suppressed[-1])

        def alive(self):
            return True

        def size(self):
            return (80, 24)

        def set_suppressed(self, flag):
            suppressed.append(bool(flag))

        def draw(self, glyphs, colours):
            pass

        def close(self):
            pass

    class StubBoard:
        def current(self):
            return "idle"

        def persona(self):
            return next(personas, "sparky")

        def satellites(self):
            return None

    class StubListener:
        def poll(self):
            pass

        def close(self):
            pass

    class StubField:
        def __init__(self, cols=80, rows=24):
            self.cols = cols
            self.rows = rows

        def set_mood(self, mood):
            pass

        def ripple(self):
            pass

        def step(self, dt):
            pass

        def cells(self):
            return np.full((self.rows, self.cols), " ", dtype=object), np.zeros((self.rows, self.cols, 3), dtype=np.uint8)

    eye_run.loop(
        StubBackend(),
        StubBoard(),
        StubListener(),
        StubField(),
        fps=20.0,
        brightness=1.0,
        reduced_motion=False,
        stop=threading.Event(),
        clock=iter([0.0, 0.05, 0.10, 0.15]).__next__,
        sleep=lambda _dt: None,
        make_field=lambda cols, rows, persona=None: StubField(cols, rows),
        max_frames=3,
    )
    assert suppressed[0] is True
    assert suppressed[-1] is False

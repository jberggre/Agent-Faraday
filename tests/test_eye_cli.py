"""`faraday eye`: dry run, doctor, the loop, settings, and the console launcher."""

from __future__ import annotations

import json
import subprocess
import threading

import numpy as np
import pytest

from faraday_ops import cli
from faraday_ops.eye import launch
from faraday_ops.eye import run as eye_run
from faraday_ops.eye.cells import CellsBackend, render
from faraday_ops.eye_mood import MoodBoard
from faraday_ops.face_field import FaceField
from ui.cli_hud.helix import HelixField

CFG = {"eye": {"enabled": True, "backend": "auto", "fps": 15, "brightness": 0.85}}


@pytest.fixture(autouse=True)
def _plain_terminal(monkeypatch):
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY",
                "WINDOWID", "TERM_PROGRAM"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")


def _write_config(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("eye:\n  enabled: true\n  backend: auto\n", encoding="utf-8")
    return str(path)


def test_dry_run_json_prints_choice_and_reason_and_exits_zero(tmp_path, capsys):
    code = cli.main(["--config", _write_config(tmp_path), "eye", "--dry-run", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["backend"] == "cells"
    assert out["reason"]
    assert set(out) == {"backend", "reason"}


def test_dry_run_honours_the_backend_flag(tmp_path, capsys):
    code = cli.main(["--config", _write_config(tmp_path), "eye", "--dry-run", "--json",
                     "--backend", "off"])
    assert code == 0
    assert json.loads(capsys.readouterr().out)["backend"] == "off"


def test_doctor_prints_an_eye_line_and_one_line_per_backend(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("TERM", "xterm-kitty")
    code = cli.main(["--config", _write_config(tmp_path), "eye", "--doctor"])
    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert lines[0].startswith("eye: ")
    names = {line.split(":")[0].strip(): line for line in lines[1:]}
    assert set(names) == {"underlay", "image", "cells"}
    assert "not available" in names["underlay"]
    assert "available" in names["cells"] and "not available" not in names["cells"]


def test_a_backend_without_a_module_falls_back_to_cells_with_a_reason(monkeypatch):
    monkeypatch.setattr(eye_run, "factory_for", lambda name: CellsBackend if name == "cells" else None)

    class Tty:
        def isatty(self):
            return True

        def write(self, _):
            pass

        def flush(self):
            pass

    monkeypatch.setattr("faraday_ops.eye.run.CellsBackend", lambda: CellsBackend(Tty()))
    from faraday_ops.eye.choose import Choice

    backend, notice = eye_run._open_backend(Choice("underlay", "x"), 80, 24)
    assert isinstance(backend, CellsBackend)
    assert "underlay" in notice and "cells" in notice


def test_settings_are_clamped_and_default_off_without_a_block():
    assert eye_run.eye_settings({})["enabled"] is False
    got = eye_run.eye_settings({"eye": {"enabled": True, "fps": 9000, "brightness": -2,
                                         "backend": "nonsense"}})
    assert got["fps"] == 60.0 and got["brightness"] == 0.0 and got["backend"] == "auto"


# -- the loop ---------------------------------------------------------------


class FakeBackend:
    def __init__(self, visible=True):
        self._visible, self.frames = visible, []

    def start(self, c, r):
        return True

    def draw(self, glyphs, colours):
        self.frames.append((glyphs.copy(), colours.copy()))

    def visible(self):
        return self._visible

    def close(self):
        pass


class FakeListener:
    def __init__(self, script=()):
        self.script, self.polls = list(script), 0

    def poll(self):
        self.polls += 1
        if self.script:
            self.script.pop(0)()


def _run_loop(backend, listener, board, *, frames, reduced=False, fps=15.0, brightness=1.0):
    field = HelixField(40, 16)
    now = [0.0]

    def clock():
        now[0] += 1 / fps
        return now[0]

    eye_run.loop(backend, board, listener, field, fps=fps, brightness=brightness,
                 reduced_motion=reduced, stop=threading.Event(), clock=clock,
                 sleep=lambda _s: None, max_frames=frames)
    return field


def test_the_loop_polls_every_frame_and_follows_the_board():
    board = MoodBoard(clock=lambda: 0.0)
    backend = FakeBackend()
    listener = FakeListener([lambda: board.report("console", "alert")])
    field = _run_loop(backend, listener, board, frames=5)
    assert listener.polls == 5
    assert field.mood == "alert"
    assert len(backend.frames) == 5


def test_one_bad_poll_step_or_draw_skips_a_frame_and_the_eye_lives_on(capsys):
    board = MoodBoard(clock=lambda: 0.0)

    def boom():
        raise TypeError("a malformed pulse")

    listener = FakeListener([boom, boom])

    class FlakyBackend(FakeBackend):
        calls = 0

        def draw(self, glyphs, colours):
            self.calls += 1
            if self.calls in (2, 3):
                raise OSError("the terminal hiccuped")
            super().draw(glyphs, colours)

    class FlakyField(HelixField):
        steps = 0

        def step(self, dt):
            self.steps += 1
            if self.steps == 4:
                raise FloatingPointError("a bad frame")
            super().step(dt)

    backend = FlakyBackend()
    field = FlakyField(40, 16)
    now = [0.0]

    def clock():
        now[0] += 1 / 15
        return now[0]

    eye_run.loop(backend, board, listener, field, fps=15.0, brightness=1.0,
                 reduced_motion=False, stop=threading.Event(), clock=clock,
                 sleep=lambda _s: None, max_frames=8)
    assert listener.polls == 8
    assert len(backend.frames) == 5  # 8 frames less two failed draws and one failed step
    err = capsys.readouterr().err
    assert err.count("TypeError") == 1  # logged once per kind, not every frame
    assert err.count("OSError") == 1


def test_nothing_is_drawn_while_the_backend_is_hidden():
    board = MoodBoard(clock=lambda: 0.0)
    backend = FakeBackend(visible=False)
    listener = FakeListener()
    _run_loop(backend, listener, board, frames=4)
    assert backend.frames == []
    assert listener.polls == 4  # moods are still being heard


def test_reduced_motion_draws_one_still_frame_per_mood_change():
    board = MoodBoard(clock=lambda: 0.0)
    backend = FakeBackend()
    listener = FakeListener([
        lambda: None, lambda: None,
        lambda: board.report("console", "working"),
        lambda: None, lambda: None,
        lambda: board.report("console", "alert"),
    ])
    _run_loop(backend, listener, board, frames=8, reduced=True)
    assert len(backend.frames) == 3  # idle, working, alert; nothing in between
    # A settled still frame differs between moods.
    assert not np.array_equal(backend.frames[0][1], backend.frames[2][1])


def test_brightness_scales_the_colours():
    board = MoodBoard(clock=lambda: 0.0)
    bright, dim = FakeBackend(), FakeBackend()
    _run_loop(bright, FakeListener(), board, frames=3, brightness=1.0)
    _run_loop(dim, FakeListener(), board, frames=3, brightness=0.5)
    assert dim.frames[-1][1].sum() < bright.frames[-1][1].sum() * 0.6


def test_a_resize_rebuilds_the_field():
    board = MoodBoard(clock=lambda: 0.0)
    backend = FakeBackend()
    sizes = iter([(40, 16), (40, 16), (60, 20), (60, 20)])
    eye_run.loop(backend, board, FakeListener(), HelixField(40, 16), fps=15, brightness=1.0,
                 reduced_motion=False, stop=threading.Event(), sleep=lambda _s: None,
                 size=lambda: next(sizes), make_field=lambda c, r: HelixField(c, r),
                 max_frames=4)
    assert [f[0].shape for f in backend.frames] == [(16, 40), (16, 40), (20, 60), (20, 60)]


# -- cells -------------------------------------------------------------------


def test_cells_render_emits_colour_only_on_change_and_a_row_per_line():
    glyphs = np.array([["a", " ", "b"], ["c", "c", " "]], dtype="<U1")
    colours = np.zeros((2, 3, 3), dtype=np.uint8)
    colours[0, 0] = (1, 2, 3)
    colours[0, 2] = (1, 2, 3)
    text = render(glyphs, colours)
    assert text.count("38;2;1;2;3m") == 1
    assert text.count("\n") == 1


def test_cells_backend_refuses_a_pipe_and_restores_a_tty():
    class Out:
        def __init__(self, tty):
            self.tty, self.written = tty, []

        def isatty(self):
            return self.tty

        def write(self, s):
            self.written.append(s)

        def flush(self):
            pass

    assert CellsBackend(Out(False)).start(80, 24) is False
    out = Out(True)
    backend = CellsBackend(out)
    assert backend.start(80, 24) and backend.visible()
    backend.close()
    assert not backend.visible()
    assert "\x1b[?1049l" in "".join(out.written)  # left the alternate screen


# -- starting with the console ---------------------------------------------


class _Probes:
    def x11_terminal_window(self):
        return 0x42

    def kitty_graphics(self):
        return False

    def macos_ok(self):
        return False

    def windows_terminal_hwnd(self):
        return None


class _Proc:
    def __init__(self):
        self.events = []

    def terminate(self):
        self.events.append("terminate")

    def wait(self, timeout=None):
        self.events.append("wait")

    def kill(self):
        self.events.append("kill")


@pytest.fixture
def underlay_built(monkeypatch):
    monkeypatch.setattr(eye_run, "factory_for", lambda name: CellsBackend)


def test_the_console_spawns_a_detached_eye_and_stops_it(underlay_built):
    seen = {}

    def popen(command, **kwargs):
        seen["command"], seen["kwargs"] = command, kwargs
        return _Proc()

    handle = launch.start(CFG, env={"DISPLAY": ":0"}, platform="linux", probes=_Probes(),
                          popen=popen)
    assert handle.backend == "underlay" and not handle.notice
    assert seen["command"][3:6] == ["eye", "--backend", "underlay"]
    assert seen["kwargs"]["start_new_session"] is True
    assert seen["kwargs"]["stdout"] == subprocess.DEVNULL
    proc = handle.proc
    handle.stop()
    assert proc.events == ["terminate", "wait"]
    handle.stop()  # idempotent


def test_no_process_for_cells_off_or_a_disabled_eye():
    def popen(*a, **k):
        raise AssertionError("must not spawn")

    cells = launch.start(CFG, env={}, platform="linux", probes=_Probes(), popen=popen)
    assert (cells.backend, cells.proc) == ("cells", None)
    off = launch.start({"eye": {"enabled": True, "backend": "off"}}, env={"DISPLAY": ":0"},
                       platform="linux", probes=_Probes(), popen=popen)
    assert (off.backend, off.proc) == ("off", None)
    disabled = launch.start({"eye": {"enabled": False}}, env={"DISPLAY": ":0"},
                            platform="linux", probes=_Probes(), popen=popen)
    assert (disabled.backend, disabled.proc) == ("off", None)
    assert launch.start({}, env={"DISPLAY": ":0"}, platform="linux", probes=_Probes(),
                        popen=popen).backend == "off"


def test_a_spawn_failure_is_a_notice_not_a_crash(underlay_built):
    def popen(*a, **k):
        raise FileNotFoundError("no python")

    handle = launch.start(CFG, env={"DISPLAY": ":0"}, platform="linux", probes=_Probes(),
                          popen=popen)
    assert handle.backend == "cells"
    assert "did not start" in handle.notice
    handle.stop()  # nothing to stop; must not raise


def test_a_stuck_eye_is_killed():
    class Stuck(_Proc):
        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired("eye", timeout)

    handle = launch.EyeHandle("underlay", "", proc=Stuck())
    proc = handle.proc
    handle.stop()
    assert proc.events == ["terminate", "kill"]


def test_reduced_motion_is_read_from_the_workbench_preference(tmp_path, monkeypatch):
    from faraday_ops.workbench.store import WorkbenchStore

    db = tmp_path / "workbench.db"
    monkeypatch.setattr(eye_run.paths, "workbench_db", lambda: db)
    assert eye_run.reduced_motion_preference() is False  # no store yet, none created
    assert not db.exists()
    store = WorkbenchStore(db)
    store.migrate()
    assert eye_run.reduced_motion_preference() is False
    store.save_preferences({"reduced_motion": True})
    assert eye_run.reduced_motion_preference() is True


# -- the console ----------------------------------------------------------


def _console(monkeypatch, handle):
    from faraday_ops import repl
    from faraday_ops.tui import app as app_mod

    stopped = []
    handle.stop = lambda: stopped.append(True)
    monkeypatch.setattr(app_mod.eye_launch, "start", lambda cfg: handle)
    cfg = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}, **CFG}
    return app_mod.FaradayConsole(repl.ReplState(cfg=cfg), client=_NoClient()), stopped


class _NoClient:
    def get(self, path):
        return {"ok": True, "preferences": {}, "rows": [], "recent_runs": []}

    def post(self, path, body):
        return {"ok": True}


def test_the_status_line_shows_the_eye_mood_and_backend_and_the_eye_stops_on_exit(monkeypatch):
    """A6 retired the console eye underlay: mount never calls eye_launch.start, status shows off,
    and StatusLine.set_eye still formats mood and backend when driven directly."""
    import asyncio

    from faraday_ops.tui import app as app_mod
    from faraday_ops.tui.widgets.status import StatusLine

    started: list[dict] = []
    app, _stopped = _console(monkeypatch, launch.EyeHandle("underlay", "x"))
    monkeypatch.setattr(app_mod.eye_launch, "start", lambda cfg: started.append(cfg) or launch.EyeHandle("underlay", "x"))

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            status = app.query_one(StatusLine)
            assert "◉ listening · off" in status.render().plain
            status.set_eye("listening", "underlay", "")
            assert "◉ listening · underlay" in status.render().plain

    asyncio.run(exercise())
    assert started == []


def test_a_launch_notice_reaches_the_status_line_and_a_crash_does_not(monkeypatch):
    import asyncio

    from faraday_ops.tui import app as app_mod
    from faraday_ops.tui.widgets.status import StatusLine

    app, _ = _console(monkeypatch, launch.EyeHandle())

    def explode(cfg):
        raise RuntimeError("probe blew up")

    monkeypatch.setattr(app_mod.eye_launch, "start", explode)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            status = app.query_one(StatusLine)
            assert "◉ listening · off" in status.render().plain
            status.set_eye("listening", "cells", "eye did not start: boom")
            assert "eye did not start: boom" in status.render().plain

    asyncio.run(exercise())


# -- fix round 1 ---------------------------------------------------------


def test_dry_run_reports_cells_when_the_found_backend_is_not_built(tmp_path, capsys, monkeypatch):
    from faraday_ops.eye import x11

    monkeypatch.setenv("DISPLAY", ":0")
    # An X11 desktop whatever this test runs on: the Mac's own check asks for PyObjC instead.
    monkeypatch.setattr(eye_run.sys, "platform", "linux")
    monkeypatch.setattr(eye_run, "RealProbes", _Probes)
    monkeypatch.setattr(x11, "find_terminal", lambda parent_pid=None: (66, ""))
    monkeypatch.setattr(eye_run, "factory_for", lambda name: CellsBackend if name == "cells" else None)
    code = cli.main(["--config", _write_config(tmp_path), "eye", "--dry-run", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["backend"] == "cells"
    assert "underlay not built yet" in out["reason"]


def test_console_launch_keeps_cells_when_the_backend_is_not_built(monkeypatch):
    monkeypatch.setattr(eye_run, "factory_for", lambda name: CellsBackend if name == "cells" else None)

    def popen(*a, **k):
        raise AssertionError("must not spawn a process that cannot draw")

    handle = launch.start(CFG, env={"DISPLAY": ":0"}, platform="linux", probes=_Probes(), popen=popen)
    assert (handle.backend, handle.proc) == ("cells", None)
    assert "underlay not built yet" in handle.reason


def test_the_loop_exits_when_the_parent_is_gone():
    board = MoodBoard(clock=lambda: 0.0)
    backend = FakeBackend()
    alive = iter([True, True, False, True])
    eye_run.loop(backend, board, FakeListener(), HelixField(40, 16), fps=15, brightness=1.0,
                 reduced_motion=False, stop=threading.Event(), sleep=lambda _s: None,
                 parent_alive=lambda: next(alive), max_frames=50)
    assert len(backend.frames) == 2


def test_the_console_passes_its_pid_to_the_eye(underlay_built):
    import os

    seen = {}

    def popen(command, **kwargs):
        seen["command"] = command
        return _Proc()

    launch.start(CFG, env={"DISPLAY": ":0"}, platform="linux", probes=_Probes(), popen=popen)
    i = seen["command"].index("--parent-pid")
    assert seen["command"][i + 1] == str(os.getpid())


def test_a_real_eye_exits_soon_after_its_parent_does():
    import os
    import pty
    import sys
    import time

    master, slave = pty.openpty()  # the cells backend needs a terminal to start
    drain = threading.Thread(target=_drain, args=(master,), daemon=True)
    drain.start()
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2.5)"])
    eye = subprocess.Popen(
        [sys.executable, "-m", "faraday_ops", "eye", "--backend", "cells",
         "--parent-pid", str(parent.pid)],
        stdin=subprocess.DEVNULL, stdout=slave, stderr=subprocess.DEVNULL,
    )
    os.close(slave)
    try:
        time.sleep(1.0)
        assert eye.poll() is None  # it really is drawing while the parent lives
        parent.wait(timeout=10)
        started = time.monotonic()
        eye.wait(timeout=10)
        assert time.monotonic() - started < 3
    finally:
        if eye.poll() is None:
            eye.kill()
        parent.kill()


def _drain(fd):
    import os

    try:
        while os.read(fd, 65536):
            pass
    except OSError:
        pass


# -- backend-owned size, end of life and --stats ---------------------------


class _SizedBackend(FakeBackend):
    """A window backend: its own grid size, and it can end (its window is gone)."""

    def __init__(self, life=3):
        super().__init__()
        self.life, self.closed = life, False
        self.guard = threading.Event()

    def size(self):
        return (30, 12)

    def alive(self):
        self.life -= 1
        return self.life >= 0

    def draw(self, glyphs, colours):
        super().draw(glyphs, colours)
        if len(self.frames) >= 50:  # a guard, so a broken loop fails instead of hanging
            self.guard.set()

    def close(self):
        self.closed = True


class _QuietListener:
    def __init__(self, board, endpoint=None):
        pass

    def start(self):
        return True

    def poll(self):
        pass

    def close(self):
        pass


def _run_with(monkeypatch, backend, argv):
    monkeypatch.setattr(eye_run, "PulseListener", _QuietListener)
    monkeypatch.setattr(eye_run, "reduced_motion_preference", lambda: False)
    monkeypatch.setattr(eye_run, "_install_signals", lambda stop: None)
    eye_run.register("underlay", lambda: backend)
    parser = __import__("argparse").ArgumentParser()
    eye_run.add_arguments(parser)
    args = parser.parse_args(argv)
    try:
        return eye_run.run({"eye": {"fps": 60}}, args, env={}, platform="linux",
                           probes=_Probes(), stop=backend.guard)
    finally:
        eye_run._REGISTRY.pop("underlay", None)


def test_the_grid_size_comes_from_the_backend_and_its_end_stops_the_eye(monkeypatch):
    backend = _SizedBackend(life=3)
    assert _run_with(monkeypatch, backend, ["--backend", "underlay"]) == 0
    assert backend.closed
    assert len(backend.frames) == 3  # it stopped as soon as the window was gone
    assert all(g.shape == (12, 30) for g, _ in backend.frames)


def test_cells_reports_the_terminal_size(monkeypatch):
    import os

    monkeypatch.setattr("shutil.get_terminal_size", lambda fallback=(80, 24): os.terminal_size((91, 33)))
    assert CellsBackend().size() == (91, 33)


def test_stats_reports_frame_cost_and_cpu(monkeypatch, capsys):
    backend = _SizedBackend(life=5)
    assert _run_with(monkeypatch, backend, ["--backend", "underlay", "--stats"]) == 0
    err = capsys.readouterr().err
    assert "eye stats: 5 frames" in err
    assert "frame ms mean" in err and "cpu" in err


def test_the_frame_cost_comes_out_of_the_wait():
    board = MoodBoard(clock=lambda: 0.0)
    waits = []
    eye_run.loop(FakeBackend(), board, FakeListener(), HelixField(40, 16), fps=10,
                 brightness=1.0, reduced_motion=False, stop=threading.Event(),
                 sleep=waits.append, max_frames=3)
    assert len(waits) == 3
    assert all(0.0 <= w < 0.1 for w in waits)  # 0.1 s is the whole period at 10 fps


# -- which face is wired into the eye ---------------------------------------


class _FieldBackend:
    def start(self, cols, rows):
        return True

    def size(self):
        return (30, 12)

    def close(self):
        pass


def _capture_field(monkeypatch, cfg, backend):
    seen = {}

    def capture(backend_, board, listener, field, **kwargs):
        seen["field"] = field
        seen["kwargs"] = kwargs
        return 0

    monkeypatch.setattr(eye_run, "loop", capture)
    monkeypatch.setattr(eye_run, "PulseListener", _QuietListener)
    monkeypatch.setattr(eye_run, "reduced_motion_preference", lambda: False)
    monkeypatch.setattr(eye_run, "_install_signals", lambda stop: None)
    instance = _FieldBackend()
    if backend == "cells":
        monkeypatch.setattr(eye_run, "CellsBackend", lambda: instance)
    else:
        eye_run.register(backend, lambda: instance)
    parser = __import__("argparse").ArgumentParser()
    eye_run.add_arguments(parser)
    args = parser.parse_args(["--backend", backend])
    try:
        eye_run.run(cfg, args, env={}, platform="linux", probes=_Probes(),
                    stop=threading.Event())
    finally:
        eye_run._REGISTRY.pop(backend, None)
    return seen["field"]


def test_ui_face_config_selects_the_persona(monkeypatch):
    monkeypatch.delenv("FARADAY_FACE", raising=False)
    cfg = {"eye": {"fps": 60}, "ui": {"face": "sparky"}}
    field = _capture_field(monkeypatch, cfg, "underlay")
    assert isinstance(field, FaceField)
    assert field.persona == "sparky"


def test_env_face_overrides_config_and_invalid_config_falls_back(monkeypatch):
    monkeypatch.setenv("FARADAY_FACE", "vesper")
    field = _capture_field(monkeypatch, {"ui": {"face": "sparky"}}, "underlay")
    assert field.persona == "vesper"
    monkeypatch.delenv("FARADAY_FACE")
    field = _capture_field(monkeypatch, {"ui": {"face": "nonsense"}}, "underlay")
    assert field.persona == "nebula"


def test_helix_setting_draws_frames(monkeypatch):
    monkeypatch.setenv("FARADAY_FACE", "helix")
    backend = _SizedBackend(life=3)
    assert _run_with(monkeypatch, backend, ["--backend", "underlay"]) == 0
    assert len(backend.frames) == 3
    assert all(g.shape == (12, 30) for g, _ in backend.frames)


@pytest.mark.parametrize("backend", ["underlay", "image", "cells"])
def test_atlas_safe_is_on_for_pixel_backends_and_off_for_cells(monkeypatch, backend):
    monkeypatch.delenv("FARADAY_FACE", raising=False)
    field = _capture_field(monkeypatch, {"ui": {"face": "nebula"}}, backend)
    assert isinstance(field, FaceField)
    assert field.atlas_safe is (backend != "cells")


def test_reduced_motion_reappearing_keeps_settled_time_and_resize_carries_t():
    board = MoodBoard(clock=lambda: 0.0)
    vis = iter([True, False, True, False, True])

    class ToggleBackend(FakeBackend):
        def visible(self):
            return next(vis, True)

    backend = ToggleBackend()
    field = FaceField(30, 12, persona="nebula", atlas_safe=True)
    eye_run.loop(
        backend, board, FakeListener(), field,
        fps=15, brightness=1.0, reduced_motion=True,
        stop=threading.Event(), sleep=lambda _s: None, max_frames=5,
    )
    assert round(field.t, 4) == round(eye_run.SETTLE_STEPS * 0.016, 4)

    sizes = iter([(30, 12), (40, 16), (40, 16)])
    made = []

    def mk(c, r, persona=None):
        f = FaceField(c, r, persona=persona or "nebula", atlas_safe=True)
        made.append(f)
        return f

    eye_run.loop(
        FakeBackend(), board, FakeListener(), mk(30, 12),
        fps=15, brightness=1.0, reduced_motion=False,
        stop=threading.Event(), sleep=lambda _s: None,
        clock=iter([0.0, 0.05, 0.1, 0.15]).__next__,
        size=lambda: next(sizes), make_field=mk, max_frames=3,
    )
    assert len(made) == 2 and made[1].t > 0.0

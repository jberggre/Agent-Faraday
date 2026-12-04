"""The eye process: poll pulses, merge moods, step the field, draw.

    listener.poll() -> board.current() -> field.set_mood() -> field.step()
        -> backend.draw()   (at `fps`, and only while the backend is visible)

Backends other than `cells` are looked up lazily by name: `register(name,
factory)` adds one, and otherwise `faraday_ops.eye.<module>` is imported and its
`create()` used (the underlay is `x11` on Linux and the BSDs, `windows` on Windows, `macos` on macOS; `image` is `kitty`). A backend that is
missing or will not start falls back to `cells` with the reason printed, so the
eye never fails to appear.

The real probes below are conservative and safe on every OS; they only claim
what they can verify cheaply.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import os
import select
import shutil
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from faraday_ops import config as config_mod
from faraday_ops import paths
from faraday_ops.eye import Backend
from faraday_ops.eye.choose import (
    REQUESTABLE,
    Choice,
    Probes,
    choose,
    image_check,
    underlay_check,
)
from faraday_ops.eye.cells import CellsBackend
from faraday_ops.eye_listen import PulseListener
from faraday_ops.eye_mood import MoodBoard
from faraday_ops.face_sources import SatelliteSource

if TYPE_CHECKING:
    import numpy as np

    from faraday_ops.face_field import FaceField

DEFAULTS: dict[str, Any] = {
    "enabled": False, "backend": "auto", "fps": 15, "brightness": 0.85,
    "backdrop": True, "backdrop_opacity": 0.88,
}
SETTLE_STEPS = 200  # 200 frames of 16 ms bring every eased value to its target
IMAGE_FPS = 10.0  # the image layer's default ceiling (--fps overrides): 6.5% of a core at 200x50 cells
IDLE_POLL_S = 0.25  # how often a hidden or still eye looks for news

_REGISTRY: dict[str, Callable[[], Backend]] = {}


def register(name: str, factory: Callable[[], Backend]) -> None:
    _REGISTRY[name] = factory


def _module_for(name: str) -> str:
    """The module that implements backend `name` on this platform."""
    if name == "underlay":
        if sys.platform.startswith("win"):
            return "windows"
        return "macos" if sys.platform == "darwin" else "x11"
    if name == "image":
        return "kitty"
    return name


def factory_for(name: str) -> Callable[[], Backend] | None:
    if name == "cells":
        return CellsBackend
    if name not in _REGISTRY:
        with contextlib.suppress(ImportError):
            module = importlib.import_module(f"faraday_ops.eye.{_module_for(name)}")
            create = getattr(module, "create", None)
            if create is not None:
                _REGISTRY.setdefault(name, create)
    return _REGISTRY.get(name)


# -- real probes (Tasks 7-8 replace the ones that say "no") ------------------


class RealProbes:
    def __init__(self, query: bool = True) -> None:
        # `query=False` never talks to the terminal (the console, which is
        # running Textual on it, must not).
        self._query = query

    def x11_terminal_window(self) -> int | None:
        """The terminal's window, found by walking this process's ancestry
        against _NET_WM_PID (WINDOWID is wrong under tmux, screen or nesting)."""
        if not os.environ.get("DISPLAY"):
            return None
        try:
            from faraday_ops.eye import x11
        except ImportError:
            return None
        window, self._x11_why = x11.find_terminal()
        return window

    def x11_why(self) -> str:
        """Why `x11_terminal_window` found nothing (empty when it found one)."""
        return getattr(self, "_x11_why", "")

    def kitty_graphics(self) -> bool:
        """The environment only pre-filters (so other terminals are never sent a
        query); on a terminal the graphics query decides."""
        ident = f"{os.environ.get('TERM', '')} {os.environ.get('TERM_PROGRAM', '')}".lower()
        guess = any(name in ident for name in ("kitty", "ghostty", "wezterm"))
        if not guess or not self._query:
            return guess
        try:
            on_tty = sys.stdout.isatty()
        except ValueError:
            on_tty = False
        if not on_tty:
            return guess
        from faraday_ops.eye import kitty

        return kitty.supports_kitty_graphics(kitty.tty_query)

    def macos_ok(self) -> bool:
        """PyObjC is importable and a known terminal's window belongs to this process."""
        if sys.platform != "darwin":
            return False
        from faraday_ops.eye import macos

        ok, self._macos_why = macos.check()
        return ok

    def macos_why(self) -> str:
        """Why `macos_ok` was False (empty when it was True)."""
        return getattr(self, "_macos_why", "")

    def windows_terminal_hwnd(self) -> int | None:
        """The console host or terminal window this process runs in."""
        if not sys.platform.startswith("win"):
            return None
        from faraday_ops.eye import windows

        hwnd, self._windows_why = windows.find_terminal()
        return hwnd

    def windows_why(self) -> str:
        """Why `windows_terminal_hwnd` found nothing (empty when it found one)."""
        return getattr(self, "_windows_why", "")


def eye_settings(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """The `eye:` block with defaults, clamped to values the loop can use."""
    block = config_mod.get(dict(cfg), "eye", default={})
    merged = {**DEFAULTS, **(block if isinstance(block, dict) else {})}
    try:
        merged["fps"] = min(60.0, max(1.0, float(merged["fps"])))
    except (TypeError, ValueError):
        merged["fps"] = float(DEFAULTS["fps"])
    try:
        merged["brightness"] = min(1.0, max(0.0, float(merged["brightness"])))
    except (TypeError, ValueError):
        merged["brightness"] = float(DEFAULTS["brightness"])
    try:
        merged["backdrop_opacity"] = min(1.0, max(0.0, float(merged["backdrop_opacity"])))
    except (TypeError, ValueError):
        merged["backdrop_opacity"] = float(DEFAULTS["backdrop_opacity"])
    merged["backdrop"] = bool(merged["backdrop"])
    if merged["backend"] not in REQUESTABLE:
        merged["backend"] = "auto"
    merged["enabled"] = bool(merged["enabled"])
    return merged


def backdrop_alpha(settings: Mapping[str, Any]) -> float:
    """The opacity of the dark layer under the art: 0 when it is switched off."""
    return float(settings["backdrop_opacity"]) if settings["backdrop"] else 0.0


def reduced_motion_preference() -> bool:
    """The workbench preference the console and the web already share."""
    db = paths.workbench_db()
    if not db.exists():
        return False
    try:
        from faraday_ops.workbench.store import WorkbenchStore

        return bool(WorkbenchStore(db).preferences().get("reduced_motion"))
    except Exception:  # noqa: BLE001 - a preference is never worth a crash
        return False


def pid_alive(pid: int) -> bool:
    """Is process `pid` still running? (Never signals it: 0 is a probe on POSIX;
    Windows uses a handle query because os.kill there would send Ctrl+C.)"""
    if os.name == "nt":
        import ctypes

        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# -- the loop ------------------------------------------------------------------


def _carry_field_state(old: Any, new: Any) -> Any:
    """Preserve animation timing, ripples, and phase easing across field resizes."""
    for attr in (
        "t",
        "_ripples",
        "_sat_names",
        "_sat_overlay",
        "_phase",
        "_target_phase",
        "_from_params",
        "_target_params",
        "_ease_progress",
    ):
        if hasattr(old, attr) and hasattr(new, attr):
            setattr(new, attr, getattr(old, attr))
    return new


def _wait_with_pump(
    duration: float,
    backend: Backend,
    stop: threading.Event,
    clock: Callable[[], float],
    cur_size: tuple[int, int] | None,
    was_visible: bool,
) -> None:
    """Sleep up to `duration` while waking promptly on backend window events."""
    pump = getattr(backend, "pump", None)
    if not callable(pump):
        if duration > 0:
            stop.wait(duration)
        return
    if duration <= 0:
        with contextlib.suppress(Exception):
            pump()
        return
    fileno_fn = getattr(backend, "fileno", None)
    fd: int | None = None
    if callable(fileno_fn):
        with contextlib.suppress(Exception):
            got = fileno_fn()
            if isinstance(got, int) and got >= 0:
                fd = got
    deadline = clock() + duration
    size_fn = getattr(backend, "size", None)
    vis_fn = getattr(backend, "visible", None)
    while not stop.is_set():
        remaining = deadline - clock()
        if remaining <= 0:
            break
        slice_s = min(0.02 if fd is not None else 0.012, remaining)
        if fd is not None:
            try:
                select.select([fd], [], [], slice_s)
            except (OSError, ValueError):
                stop.wait(min(0.012, remaining))
        else:
            stop.wait(slice_s)
        if stop.is_set():
            break
        moved = False
        with contextlib.suppress(Exception):
            moved = bool(pump())
        if moved:
            if callable(size_fn) and cur_size is not None:
                with contextlib.suppress(Exception):
                    if size_fn() != cur_size:
                        return
            if callable(vis_fn):
                with contextlib.suppress(Exception):
                    if bool(vis_fn()) != was_visible:
                        return


def loop(
    backend: Backend,
    board: MoodBoard,
    listener: PulseListener,
    field: Any,
    *,
    fps: float,
    brightness: float,
    reduced_motion: bool,
    stop: threading.Event,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] | None = None,
    size: Callable[[], tuple[int, int]] | None = None,
    make_field: Callable[..., Any] | None = None,
    max_frames: int | None = None,
    parent_alive: Callable[[], bool] | None = None,
    costs: list[float] | None = None,
    satellite_source: SatelliteSource | None = None,
) -> int:
    """Run until `stop` is set (or `max_frames` iterations). Returns frames drawn.

    `costs`, when given, collects each animated frame's step + cells + draw time
    in seconds (for `--stats`)."""
    period = 1.0 / fps
    logged: set[str] = set()

    def survived(what: str, exc: Exception) -> None:
        # One bad pulse or frame is skipped, not fatal; each kind is logged once.
        key = f"{what}:{type(exc).__name__}"
        if key not in logged:
            logged.add(key)
            print(f"faraday eye: skipped a {what} ({type(exc).__name__}: {exc})", file=sys.stderr)

    def set_satellites() -> None:
        if satellite_source is None or not hasattr(field, "set_satellites"):
            return
        with contextlib.suppress(Exception):
            try:
                field.set_satellites(satellite_source.names())
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                survived("satellite source", exc)

    def wait_slice(duration: float, cur_size: tuple[int, int] | None, vis_state: bool) -> None:
        if sleep is not None:
            sleep(duration)
        else:
            _wait_with_pump(duration, backend, stop, clock, cur_size, vis_state)

    last = clock()
    shown = ""
    persona_shown = ""  # the persona the console asked for, once it has asked
    last_settled: tuple[str, int, int, str] | None = None
    was_visible = False
    drawn = ticks = 0
    while not stop.is_set() and (max_frames is None or ticks < max_frames):
        ticks += 1
        if parent_alive is not None:
            try:
                if not parent_alive():
                    break
            except Exception as exc:  # noqa: BLE001
                survived("parent", exc)
                break
        try:
            listener.poll()
        except Exception as exc:  # noqa: BLE001 - a bad pulse must not end the eye
            survived("pulse", exc)
        wanted = board.persona()
        if wanted and wanted != persona_shown and make_field is not None:
            if wanted == "bare":
                persona_shown = "bare"
                if hasattr(backend, "set_suppressed"):
                    backend.set_suppressed(True)
            else:
                if hasattr(backend, "set_suppressed"):
                    backend.set_suppressed(False)
                cols, rows = size() if size is not None else (field.cols, field.rows)
                field = make_field(cols, rows, persona=wanted)
                persona_shown = wanted
                last_settled = None
                shown = ""
        if size is not None and make_field is not None:
            cols, rows = size()
            if (cols, rows) != (field.cols, field.rows):
                prev = field
                rebuild_persona = None if persona_shown == "bare" else persona_shown
                field = make_field(cols, rows, persona=rebuild_persona) if rebuild_persona else make_field(cols, rows)
                _carry_field_state(prev, field)
                shown = ""  # a new field has to be drawn again
        mood = board.current()
        now = clock()
        dt = min(0.1, max(0.0, now - last))
        last = now
        changed = mood != shown
        if changed:
            try:
                field.set_mood(mood)
            except KeyError:
                mood = "idle"
                field.set_mood(mood)
            if shown and mood != "sleeping" and not reduced_motion:
                field.ripple()
            shown = mood
        try:
            visible = bool(backend.visible())
        except Exception as exc:  # noqa: BLE001
            survived("visibility", exc)
            visible = False
        cur_size = (field.cols, field.rows)
        if reduced_motion:
            # One still frame per settled mood/size/persona (or redraw without stepping on focus gain).
            settled_key = (persona_shown, field.cols, field.rows, mood)
            needs_settle = settled_key != last_settled
            if needs_settle or (visible and not was_visible):
                set_satellites()
                try:
                    if needs_settle:
                        for _ in range(SETTLE_STEPS):
                            field.step(0.016)
                        last_settled = settled_key
                    if visible:
                        backend.draw(*_frame(field, brightness))
                        drawn += 1
                except Exception as exc:  # noqa: BLE001 - skip the frame, keep the eye
                    survived("frame", exc)
            was_visible = visible
            wait_slice(IDLE_POLL_S, cur_size, visible)
            continue
        began = time.perf_counter()
        set_satellites()
        try:
            field.step(dt)
            if visible:
                backend.draw(*_frame(field, brightness))
                drawn += 1
                if costs is not None:
                    costs.append(time.perf_counter() - began)
        except Exception as exc:  # noqa: BLE001 - skip the frame, keep the eye
            survived("frame", exc)
        was_visible = visible
        # The frame's own cost comes out of the period, so `fps` is what is drawn.
        wait_slice(
            max(0.0, period - (time.perf_counter() - began)) if visible else IDLE_POLL_S,
            cur_size,
            visible,
        )
    return drawn


def _frame(field: Any, brightness: float) -> tuple["np.ndarray", "np.ndarray"]:
    glyphs, colours = field.cells()
    if brightness < 1.0:
        colours = (colours * brightness).astype(colours.dtype)
    return glyphs, colours


# -- command line -----------------------------------------------------------


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--backend", choices=REQUESTABLE, default=None, help="override eye.backend")
    parser.add_argument("--fps", type=float, default=None, help="override eye.fps")
    parser.add_argument("--brightness", type=float, default=None, help="override eye.brightness (0-1)")
    parser.add_argument(
        "--parent-pid", type=int, default=None,
        help="exit when this process is gone (the console passes its own)",
    )
    parser.add_argument("--doctor", action="store_true", help="say which backends work here and why")
    parser.add_argument("--dry-run", action="store_true", help="print the chosen backend and exit")
    parser.add_argument("--json", action="store_true", help="with --dry-run, print JSON")
    parser.add_argument(
        "--stats", action="store_true",
        help="on exit, print frame cost (step + cells + draw) and CPU use to stderr",
    )


def _describe(
    env: Mapping[str, str], platform: str, probes: Probes
) -> list[tuple[str, bool, str]]:
    rows = []
    for name, check in (("underlay", underlay_check), ("image", image_check)):
        ok, why = check(env, platform, probes)
        if ok and factory_for(name) is None:
            ok, why = False, f"{why}, but its backend is not built yet"
        rows.append((name, ok, why))
    rows.append(("cells", True, "characters in the terminal; works everywhere"))
    return rows


def run(
    cfg: Mapping[str, Any],
    args: argparse.Namespace,
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    probes: Probes | None = None,
    stop: threading.Event | None = None,
    satellite_source: SatelliteSource | None = None,
) -> int:
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    probes = probes or RealProbes()
    settings = eye_settings(cfg)
    requested = args.backend or settings["backend"]
    choice = choose(
        env, platform, probes, requested, available=lambda name: factory_for(name) is not None
    )

    if args.dry_run:
        if args.json:
            print(json.dumps({"backend": choice.backend, "reason": choice.reason}))
        else:
            print(f"eye: {choice.backend} ({choice.reason})")
        return 0
    if args.doctor:
        print(f"eye: {choice.backend} ({choice.reason})")
        for name, ok, why in _describe(env, platform, probes):
            print(f"  {name}: {'available' if ok else 'not available'} ({why})")
        return 0
    if choice.backend == "off":
        print("eye: off")
        return 0

    fps = settings["fps"] if args.fps is None else min(60.0, max(1.0, args.fps))
    if args.fps is None and choice.backend == "image":
        fps = min(fps, IMAGE_FPS)  # every frame is a transmitted image
    brightness = (
        settings["brightness"] if args.brightness is None else min(1.0, max(0.0, args.brightness))
    )
    cols, rows = shutil.get_terminal_size((80, 24))
    backend, notice = _open_backend(choice, cols, rows, backdrop_alpha(settings))
    if backend is None:
        print(f"eye: {notice}", file=sys.stderr)
        return 1
    if notice:
        print(f"eye: {notice}", file=sys.stderr)

    cols, rows = backend.size()
    board = MoodBoard()
    listener = PulseListener(board)
    if not listener.start():
        print("eye: no pulse listener; the eye will stay idle", file=sys.stderr)
    stop = stop or threading.Event()
    _install_signals(stop)

    from faraday_ops.face_field import FaceField
    from faraday_ops.face_settings import get_face_setting
    from ui.cli_hud.helix import HelixField

    source = satellite_source if satellite_source is not None else SatelliteSource()

    def make_field(c: int, r: int, persona: str | None = None) -> HelixField | FaceField:
        persona = persona or get_face_setting(dict(cfg))
        if persona == "helix":
            return HelixField(c, r)
        return FaceField(
            c,
            r,
            persona=persona,
            palette_id="classic",
            state_dir=str(paths.subdir("state")),
            atlas_safe=choice.backend != "cells",
        )  # the loop sets its mood and satellites on the next frame

    checks: list[Callable[[], bool]] = []
    if args.parent_pid:
        checks.append(lambda: pid_alive(args.parent_pid))
    backend_alive = getattr(backend, "alive", None)
    if callable(backend_alive):
        checks.append(backend_alive)
    costs: list[float] | None = [] if getattr(args, "stats", False) else None
    cpu0, wall0 = time.process_time(), time.monotonic()
    try:
        loop(
            backend,
            board,
            listener,
            make_field(cols, rows),
            fps=fps,
            brightness=brightness,
            reduced_motion=reduced_motion_preference(),
            stop=stop,
            parent_alive=(lambda: all(check() for check in checks)) if checks else None,
            size=backend.size,
            make_field=make_field,
            costs=costs,
            satellite_source=source,
        )
    finally:
        backend.close()
        listener.close()
        with contextlib.suppress(Exception):
            source.close()
        if costs is not None:
            print(stats_line(costs, time.process_time() - cpu0, time.monotonic() - wall0),
                  file=sys.stderr)
    return 0


def stats_line(costs: list[float], cpu_s: float, wall_s: float) -> str:
    """One line for `--stats`: frames, frame cost in ms, and CPU as % of one core."""
    if costs:
        ms = sorted(c * 1000 for c in costs)
        p95 = ms[min(len(ms) - 1, int(len(ms) * 0.95))]
        cost = f"frame ms mean {sum(ms) / len(ms):.1f} p95 {p95:.1f} max {ms[-1]:.1f}"
    else:
        cost = "frame ms mean - p95 - max -"
    cpu = 100.0 * cpu_s / wall_s if wall_s > 0 else 0.0
    return (f"eye stats: {len(costs)} frames in {wall_s:.1f} s; {cost}; "
            f"cpu {cpu:.1f}% of one core ({cpu_s:.2f} s)")


def _open_backend(
    choice: Choice, cols: int, rows: int, backdrop: float = 0.0
) -> tuple[Backend | None, str]:
    """The started backend and a notice; `cells` is the fallback for all others."""
    reason = ""
    if choice.backend != "cells":
        factory = factory_for(choice.backend)
        if factory is None:
            reason = f"{choice.backend} backend is not built yet; using cells"
        else:
            try:
                backend = factory()
                setter = getattr(backend, "set_backdrop", None)
                if callable(setter):
                    setter(backdrop)  # a backend with no transparent window has nothing to set
                if backend.start(cols, rows):
                    return backend, ""
                reason = f"{choice.backend} would not start; using cells"
            except Exception as exc:  # noqa: BLE001 - fall back, never fail to appear
                reason = f"{choice.backend} failed ({type(exc).__name__}); using cells"
    cells = CellsBackend()
    if cells.start(cols, rows):
        return cells, reason
    return None, reason or "no terminal to draw in; run it in a terminal or pick another backend"


def _install_signals(stop: threading.Event) -> None:
    def handler(_signum: int, _frame: Any) -> None:
        stop.set()

    for name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is not None:
            with contextlib.suppress(ValueError, OSError):  # not the main thread
                signal.signal(sig, handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="faraday eye", description=__doc__)
    parser.add_argument("--config", default=None)
    add_arguments(parser)
    args = parser.parse_args(argv)
    try:
        cfg = config_mod.load(args.config)
    except config_mod.ConfigError as exc:
        print(f"[faraday] {exc}", file=sys.stderr)
        return 1
    return run(cfg, args)

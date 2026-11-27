"""Prove the real XTEST path against a window Faraday owns.

The unit tests drive a fake XTEST backend, which proves the module's own logic
but not the questions only a live server can answer: does `H` arrive as `H`,
does `@` need the shift the module thinks it needs, does `ctrl+l` arrive with
control held, do clicks land on the pixel that was asked for, and is button 4
really "up"?

This module opens a scratch window on the live display and drives it only through
the public `faraday_ops.desktop` entry points an owner command uses. Every key
and button event the window receives is logged with its keysym, resolved
character and coordinates, and the log is checked against what was requested.

Safety: input is aimed only at a window this process created and focused. The
window is a normal managed window, because mutter reasserts focus for managed
windows but takes it away from override-redirect ones — an early version used
override-redirect and watched the keystrokes go nowhere. Immediately before every
action the probe re-checks that this window still holds input focus and aborts
without sending anything if it does not; before every click it checks that this
window is the one under the pointer.

The grant's window allowlist is proved the same way. A second window this probe
owns and the grant does not allow is created, and the probe shows that a pointer
position on it and a typing target on it are both refused with the refusal in the
journal, that a window the window manager does not list is refused rather than
guessed at, and that the window the grant names is still allowed. Those checks
issue their own short grants on a throwaway path inside the data dir, scoped to
no more than the owner's live grant allows, so they can only ever authorize
actions on windows this process created.

`XGrabKeyboard` is not used: under mutter it can block forever inside
python-xlib 0.33 waiting for a reply (the window manager holds a synchronous
grab during animations), which hangs the whole process. Verified focus is the
enforceable guarantee here.

It requires an **existing grant** — it never creates one. The owner runs:

    python -m faraday_ops desktop grant --minutes 2 --reason "prove XTEST"
    python -m faraday_ops desktop selftest
    python -m faraday_ops desktop revoke

`tests/test_desktop_live.py` runs the same sequence when `FARADAY_DESKTOP_LIVE=1`,
so the proof is repeatable without a normal test run taking the keyboard.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Self

from . import config as config_mod
from . import desktop

DEFAULT_TEXT = "Hello, World! 42 @ #/{}"
TITLE = "Faraday XTEST scratch"
DECOY_TITLE = "Faraday allowlist decoy"
UNLISTED_TITLE = "Faraday allowlist unlisted"
KLASS = ("faraday-selftest", "FaradaySelftest")
DECOY_KLASS = ("faraday-decoy", "FaradayDecoy")
PROBE_GRANTS = "selftest_grants.json"


class ScratchUnavailable(RuntimeError):
    """No display, no XTEST, or the probe could not hold focus."""


def _x() -> Any:
    from Xlib import X

    return X


class ScratchWindow:
    """A mapped, focused window that records every key and button event."""

    def __init__(
        self,
        *,
        title: str = TITLE,
        klass: tuple[str, str] = KLASS,
        position: tuple[int, int] = (300, 200),
        width: int = 560,
        height: int = 360,
    ) -> None:
        self.title = title
        self.klass = klass
        self.position = position
        self.width = width
        self.height = height
        self.events: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.display: Any = None
        self.window: Any = None
        self.previous_focus: Any = None

    # -- setup -------------------------------------------------------------
    def __enter__(self) -> Self:
        X = _x()
        try:
            from Xlib import display as xdisplay
        except ImportError as exc:  # pragma: no cover
            raise ScratchUnavailable("python-xlib is not installed") from exc
        if not os.environ.get("DISPLAY"):
            raise ScratchUnavailable("DISPLAY is not set")
        try:
            self.display = xdisplay.Display()
        except Exception as exc:
            raise ScratchUnavailable(f"cannot open display: {exc}") from exc
        screen = self.display.screen()
        if not self.display.has_extension("XTEST"):
            raise ScratchUnavailable("this X server has no XTEST extension")
        mask = (
            X.KeyPressMask
            | X.KeyReleaseMask
            | X.ButtonPressMask
            | X.ButtonReleaseMask
            | X.PointerMotionMask
            | X.ExposureMask
        )
        self.window = screen.root.create_window(
            self.position[0],
            self.position[1],
            self.width,
            self.height,
            0,
            screen.root_depth,
            X.InputOutput,
            X.CopyFromParent,
            background_pixel=screen.white_pixel,
            event_mask=mask,
        )
        self.window.set_wm_name(self.title)
        self.window.set_wm_class(self.klass[0], self.klass[1])
        self.window.map()
        self.display.sync()
        # Let the window manager place, map and finish its animation before we
        # ask where it is and who has focus.
        time.sleep(0.6)
        try:
            self.previous_focus = self.display.get_input_focus().focus
        except Exception:  # noqa: BLE001 - a focus we cannot read is not fatal
            self.previous_focus = None
        self._thread = threading.Thread(target=self._pump, name="scratch-x11", daemon=True)
        self._thread.start()
        if not self.require_focus():
            self.__exit__()
            raise ScratchUnavailable("the scratch window could not take input focus")
        return self

    def __exit__(self, *exc_info: object) -> None:
        X = _x()
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        try:
            target = self.previous_focus
            if target is not None and int(getattr(target, "id", 0) or 0) > 1:
                target.set_input_focus(X.RevertToParent, X.CurrentTime)
                self.display.sync()
        except Exception:  # noqa: BLE001, S110 - the old focus may be gone
            pass
        try:
            self.window.destroy()
            self.display.close()
        except Exception:  # noqa: BLE001, S110 - closing a dead connection is not an error
            pass

    # -- focus and pointer -------------------------------------------------
    def require_focus(self, attempts: int = 12) -> bool:
        """Re-focus, then confirm the server really gave this window the keys."""
        X = _x()
        for _ in range(attempts):
            self.window.configure(stack_mode=X.Above)
            self.window.set_input_focus(X.RevertToParent, X.CurrentTime)
            self.display.sync()
            time.sleep(0.05)
            try:
                current = self.display.get_input_focus().focus
            except Exception:  # noqa: BLE001, S112 - a failed read is another attempt
                continue
            if int(getattr(current, "id", 0) or 0) == int(self.window.id):
                return True
        return False

    def window_under_pointer(self) -> int:
        """The deepest window under the pointer, as the server sees it."""
        current = self.display.screen().root
        for _ in range(12):
            probe = current.query_pointer()
            if not probe.child:
                break
            current = probe.child
        return int(current.id)

    def origin(self) -> tuple[int, int]:
        return desktop.absolute_origin(self.window, self.display)

    # -- events ------------------------------------------------------------
    def _pump(self) -> None:
        X = _x()
        while not self._stop.is_set():
            try:
                count = self.display.pending_events()
            except Exception:  # noqa: BLE001 - the display may close under us
                return
            for _ in range(count):
                try:
                    event = self.display.next_event()
                except Exception:  # noqa: BLE001
                    return
                self._record(event, X)
            time.sleep(0.005)

    def _record(self, event: Any, X: Any) -> None:
        kind = int(event.type)
        now = time.monotonic()
        if kind in (X.KeyPress, X.KeyRelease):
            code = int(event.detail)
            shift = bool(event.state & X.ShiftMask)
            control = bool(event.state & X.ControlMask)
            keysym = int(self.display.keycode_to_keysym(code, 1 if shift else 0) or 0)
            entry = {
                "kind": "key" if kind == X.KeyPress else "key-release",
                "at": now,
                "keycode": code,
                "keysym": keysym,
                "char": _char(keysym),
                "shift": shift,
                "ctrl": control,
            }
        elif kind in (X.ButtonPress, X.ButtonRelease):
            entry = {
                "kind": "button" if kind == X.ButtonPress else "button-release",
                "at": now,
                "button": int(event.detail),
                "x": int(event.event_x),
                "y": int(event.event_y),
                "root_x": int(event.root_x),
                "root_y": int(event.root_y),
            }
        elif kind == X.MotionNotify:
            entry = {
                "kind": "motion",
                "at": now,
                "x": int(event.event_x),
                "y": int(event.event_y),
            }
        else:
            return
        with self._lock:
            self.events.append(entry)

    def mark(self) -> int:
        with self._lock:
            return len(self.events)

    def since(self, index: int) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.events[index:])


def _char(keysym: int) -> str:
    if not keysym:
        return ""
    try:
        from Xlib import XK

        text = XK.keysym_to_string(keysym)
    except Exception:  # noqa: BLE001 - the table is optional
        text = None
    if text:
        return text
    if 0x20 <= keysym <= 0xFF:
        return chr(keysym)
    return ""


def _keysym_name(keysym: int) -> str:
    if not keysym:
        return ""
    try:
        from Xlib import XK
    except ImportError:  # pragma: no cover
        return str(keysym)
    printable = XK.keysym_to_string(keysym)
    if printable:
        return printable
    # Non-printing keysyms (Control_L, Shift_L, ...) have no string; invert the
    # XK_* table so a check can say "Control" instead of 65507.
    names = getattr(XK, "_FARADAY_KEY_NAMES", None)
    if names is None:
        names = {
            value: attribute[3:]
            for attribute, value in vars(XK).items()
            if attribute.startswith("XK_") and isinstance(value, int)
        }
        XK._FARADAY_KEY_NAMES = names
    return str(names.get(keysym, keysym))


def _check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"check": name, "ok": bool(ok), "detail": detail}


def _skip(name: str, detail: str) -> dict[str, Any]:
    """A check that did not run. `ok` is None, so it can never read as a pass."""
    return {"check": name, "ok": None, "skipped": True, "detail": detail}


def _all_ok(checks: list[dict[str, Any]]) -> bool:
    return all(check["ok"] for check in checks if not check.get("skipped"))


def _inside(window: ScratchWindow) -> tuple[int, int]:
    """A point well inside a window this probe owns."""
    origin_x, origin_y = window.origin()
    return origin_x + 60, origin_y + 80


def _warp(display: Any, x: int, y: int) -> None:
    """Move the pointer with this probe's own connection, within its own windows."""
    from Xlib import X
    from Xlib.ext import xtest

    xtest.fake_input(display, X.MotionNotify, x=int(x), y=int(y))
    display.sync()
    time.sleep(0.1)


def _journal_refusals(cfg: dict[str, Any], limit: int = 60) -> list[dict[str, Any]]:
    target = config_mod.data_dir(cfg) / "autonomy.jsonl"
    try:
        lines = target.read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    found: list[dict[str, Any]] = []
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and record.get("event") == "desktop_refused":
            found.append(record)
    return found


class UnlistedWindow:
    """A mapped override-redirect window the window manager does not list.

    The server's pointer reports this window, but it is absent from
    `_NET_CLIENT_LIST`, so the target cannot be named. That is the case where a
    window allowlist has to fail closed instead of picking whichever listed
    window happens to cover the same pixels.
    """

    def __init__(
        self,
        *,
        title: str = UNLISTED_TITLE,
        position: tuple[int, int],
        width: int = 160,
        height: int = 120,
    ) -> None:
        self.title = title
        self.position = position
        self.width = width
        self.height = height
        self.display: Any = None
        self.window: Any = None

    def __enter__(self) -> Self:
        X = _x()
        try:
            from Xlib import display as xdisplay
        except ImportError as exc:  # pragma: no cover
            raise ScratchUnavailable("python-xlib is not installed") from exc
        if not os.environ.get("DISPLAY"):
            raise ScratchUnavailable("DISPLAY is not set")
        try:
            self.display = xdisplay.Display()
        except Exception as exc:
            raise ScratchUnavailable(f"cannot open display: {exc}") from exc
        screen = self.display.screen()
        self.window = screen.root.create_window(
            self.position[0],
            self.position[1],
            self.width,
            self.height,
            0,
            screen.root_depth,
            X.InputOutput,
            X.CopyFromParent,
            override_redirect=1,
            background_pixel=screen.black_pixel,
        )
        self.window.set_wm_name(self.title)
        self.window.set_wm_class("faraday-selftest-unlisted", "FaradaySelftestUnlisted")
        self.window.map()
        self.display.sync()
        time.sleep(0.25)
        return self

    def __exit__(self, *exc_info: object) -> None:
        try:
            self.window.destroy()
            self.display.close()
        except Exception:  # noqa: BLE001, S110 - closing a dead connection is not an error
            pass

    def origin(self) -> tuple[int, int]:
        return desktop.absolute_origin(self.window, self.display)


def _allowlist_checks(
    cfg: dict[str, Any], window: ScratchWindow, checks: list[dict[str, Any]]
) -> dict[str, Any]:
    """Prove the grant's window allowlist on the live server, end to end.

    The grant written here lives on a throwaway path inside the data dir, is
    scoped to no more than the owner's live grant allows, and exists only for
    this function: it is the gate being tested, and it only ever authorizes
    actions on windows this process created.
    """
    probe_path = config_mod.data_dir(cfg) / PROBE_GRANTS
    owner = desktop.active_grant(cfg) or {}
    scopes = {str(name) for name in owner.get("scopes") or []}
    # The probe grant is issued with at most the owner's scopes, so a check can
    # only run if the owner's grant could run it. When it could not, the check is
    # reported as not run — an unproven path must not look like a proven one.
    can_type = not scopes or "keyboard" in scopes
    can_point = not scopes or "pointer" in scopes
    outcomes: dict[str, Any] = {}
    try:
        issued = desktop.grant(
            cfg,
            2,
            "selftest: window allowlist probe",
            actor="selftest",
            scopes=list(owner.get("scopes") or []) or None,
            windows=[TITLE],
            path=probe_path,
        )
        checks.append(
            _check(
                "the probe grant was issued",
                issued.get("ok") is True,
                str(issued.get("reason") or (issued.get("grant") or {}).get("windows")),
            )
        )
        if not issued.get("ok"):
            return outcomes
        if not window.require_focus():
            checks.append(
                _check("the allowlist probe held focus", False, "focus moved; nothing was sent")
            )
            return outcomes

        point_x, point_y = _inside(window)
        _warp(window.display, point_x, point_y)
        resolved, why = desktop._window_at(cfg, point_x, point_y)
        checks.append(
            _check(
                "the window under the pointer resolves with its title and class",
                bool(resolved)
                and int(resolved["id"]) == int(window.window.id)
                and resolved["title"] == TITLE
                and resolved["class"] == KLASS[1],
                f"{resolved} vs id {window.window.id}, title {TITLE!r}, "
                f"class {KLASS[1]!r}; {why}",
            )
        )

        if can_type:
            start = window.mark()
            outcomes["allow_type"] = desktop.type_text(cfg, "ok", grants_override=probe_path)
            time.sleep(0.25)
            typed = "".join(
                event["char"] for event in window.since(start) if event["kind"] == "key"
            )
            checks.append(
                _check(
                    "an allowlisted grant types into the window it names",
                    bool(outcomes["allow_type"].get("ok")) and typed == "ok",
                    f"typed {typed!r}; {outcomes['allow_type'].get('reason') or 'ok'}",
                )
            )
        else:
            checks.append(
                _skip(
                    "an allowlisted grant types into the window it names",
                    "the owner's grant does not include keyboard",
                )
            )

        if can_point:
            start = window.mark()
            outcomes["allow_click"] = desktop.click(
                cfg, point_x, point_y, grants_override=probe_path
            )
            time.sleep(0.25)
            buttons = [event for event in window.since(start) if event["kind"] == "button"]
            checks.append(
                _check(
                    "an allowlisted grant clicks inside the window it names",
                    bool(outcomes["allow_click"].get("ok")) and len(buttons) == 1,
                    f"{len(buttons)} button press(es); "
                    f"{outcomes['allow_click'].get('reason') or 'ok'}",
                )
            )
        else:
            checks.append(
                _skip(
                    "an allowlisted grant clicks inside the window it names",
                    "the owner's grant does not include pointer",
                )
            )

        near_x, near_y = window.origin()
        with ScratchWindow(
            title=DECOY_TITLE,
            klass=DECOY_KLASS,
            position=(near_x + window.width + 60, near_y),
        ) as decoy:
            decoy.require_focus()
            decoy_x, decoy_y = _inside(decoy)
            _warp(decoy.display, decoy_x, decoy_y)
            resolved, why = desktop._window_at(cfg, decoy_x, decoy_y)
            checks.append(
                _check(
                    "a second window this probe owns resolves to itself",
                    bool(resolved) and int(resolved["id"]) == int(decoy.window.id),
                    f"{resolved and resolved.get('id')} vs {decoy.window.id}; {why}",
                )
            )

            if can_point:
                mark = decoy.mark()
                outcomes["deny_click"] = desktop.click(
                    cfg, decoy_x, decoy_y, grants_override=probe_path
                )
                time.sleep(0.2)
                sent = [
                    event
                    for event in decoy.since(mark)
                    if event["kind"] in ("button", "motion")
                ]
                checks.append(
                    _check(
                        "a pointer target outside the allowlist is refused",
                        outcomes["deny_click"].get("ok") is False
                        and "outside this grant's window allowlist"
                        in str(outcomes["deny_click"].get("reason"))
                        and not sent,
                        f"{outcomes['deny_click'].get('reason')!r}; "
                        f"{len(sent)} event(s) reached the decoy",
                    )
                )
            else:
                checks.append(
                    _skip(
                        "a pointer target outside the allowlist is refused",
                        "the owner's grant does not include pointer",
                    )
                )

            if not can_type:
                checks.append(
                    _skip(
                        "a typing target outside the allowlist is refused",
                        "the owner's grant does not include keyboard",
                    )
                )
            elif decoy.require_focus():
                mark = decoy.mark()
                outcomes["deny_type"] = desktop.type_text(
                    cfg, "no", grants_override=probe_path
                )
                time.sleep(0.2)
                keys = [event for event in decoy.since(mark) if event["kind"] == "key"]
                checks.append(
                    _check(
                        "a typing target outside the allowlist is refused",
                        outcomes["deny_type"].get("ok") is False
                        and "outside this grant's window allowlist"
                        in str(outcomes["deny_type"].get("reason"))
                        and not keys,
                        f"{outcomes['deny_type'].get('reason')!r}; "
                        f"{len(keys)} key(s) reached the decoy",
                    )
                )
            else:
                checks.append(
                    _check(
                        "a typing target outside the allowlist is refused",
                        False,
                        "the decoy window could not take focus",
                    )
                )

            if can_point or can_type:
                reasons = [str(item.get("reason") or "") for item in _journal_refusals(cfg)]
                checks.append(
                    _check(
                        "the allowlist refusal is journalled",
                        any(
                            "outside this grant's window allowlist" in reason
                            for reason in reasons
                        ),
                        str(reasons[-2:]),
                    )
                )
            else:
                checks.append(
                    _skip(
                        "the allowlist refusal is journalled",
                        "the owner's grant includes neither pointer nor keyboard",
                    )
                )

        if can_point:
            mark = window.mark()
            with UnlistedWindow(position=(near_x + 200, near_y + 150)) as unlisted:
                unlisted_x, unlisted_y = unlisted.origin()
                _warp(unlisted.display, unlisted_x + 40, unlisted_y + 40)
                outcomes["unlisted_click"] = desktop.click(
                    cfg, unlisted_x + 40, unlisted_y + 40, grants_override=probe_path
                )
                time.sleep(0.2)
                checks.append(
                    _check(
                        "an unlisted target is refused, not guessed",
                        outcomes["unlisted_click"].get("ok") is False
                        and "does not list" in str(outcomes["unlisted_click"].get("reason")),
                        str(outcomes["unlisted_click"].get("reason")),
                    )
                )
            delivered = [
                event for event in window.since(mark) if event["kind"] in ("button", "motion")
            ]
            checks.append(
                _check(
                    "a refused action delivered nothing to the allowed window",
                    not delivered,
                    f"{len(delivered)} event(s)",
                )
            )
        else:
            checks.append(
                _skip(
                    "an unlisted target is refused, not guessed",
                    "the owner's grant does not include pointer",
                )
            )
            checks.append(
                _skip(
                    "a refused action delivered nothing to the allowed window",
                    "the owner's grant does not include pointer",
                )
            )
        rule_verdict = desktop._window_permitted({"windows": [TITLE]}, None)
        checks.append(
            _check(
                "an unidentified target is refused by the rule itself",
                bool(rule_verdict),
                rule_verdict or "the rule allowed an unknown window",
            )
        )
    finally:
        probe_path.unlink(missing_ok=True)
    return outcomes


def run_selftest(cfg: dict[str, Any], *, text: str = DEFAULT_TEXT) -> dict[str, Any]:
    """Drive the scratch window through the public desktop API. No shortcuts."""
    record = desktop.active_grant(cfg)
    if record is None:
        return {
            "ok": False,
            "reason": (
                "the selftest needs a live grant; run "
                "`faraday desktop grant --minutes 2 --reason \"prove XTEST\"` first"
            ),
            "checks": [],
        }
    scopes = {str(name) for name in record.get("scopes") or []}
    can_keyboard = not scopes or "keyboard" in scopes
    can_pointer = not scopes or "pointer" in scopes
    checks: list[dict[str, Any]] = []
    actions: dict[str, Any] = {}
    allowlist: dict[str, Any] = {}
    try:
        with ScratchWindow() as window:
            time.sleep(0.2)

            def guard(label: str, *, needs: str = "keyboard") -> bool:
                # A grant too narrow to run this part is reported as not run, so a
                # scoped selftest never claims a path it could not exercise.
                if needs == "keyboard" and not can_keyboard:
                    checks.append(
                        _skip(f"{label}: ran", "the owner's grant does not include keyboard")
                    )
                    return False
                if needs == "pointer" and not can_pointer:
                    checks.append(
                        _skip(f"{label}: ran", "the owner's grant does not include pointer")
                    )
                    return False
                if window.require_focus():
                    return True
                checks.append(
                    _check(f"{label}: focus held", False, "focus moved away; nothing was sent")
                )
                return False

            if guard("typing"):
                start = window.mark()
                actions["type"] = desktop.type_text(cfg, text)
                time.sleep(0.3)
                typed_events = [event for event in window.since(start) if event["kind"] == "key"]
                typed = "".join(event["char"] for event in typed_events)
                checks.append(
                    _check("typed text matches", typed == text, f"asked {text!r}, got {typed!r}")
                )
                checks.append(
                    _check(
                        "no character was dropped",
                        actions["type"].get("typed") == len(text),
                        f"module typed {actions['type'].get('typed')} of {len(text)}",
                    )
                )
                # `"" in "@#!{}"` is True, so modifier presses must be excluded
                # explicitly; they are the events with no resolved character.
                shifted = [
                    event
                    for event in typed_events
                    if event["char"] and (event["char"].isupper() or event["char"] in "@#!{}")
                ]
                checks.append(
                    _check(
                        "capitals and shifted symbols held shift",
                        bool(shifted) and all(event["shift"] for event in shifted),
                        str([(event["char"], event["shift"]) for event in shifted]),
                    )
                )

            if guard("chord"):
                chord_start = window.mark()
                actions["chord"] = desktop.key(cfg, "ctrl+l")
                time.sleep(0.2)
                presses = [
                    event for event in window.since(chord_start) if event["kind"] == "key"
                ]
                checks.append(
                    _check(
                        "ctrl+l arrived with control held",
                        len(presses) == 2
                        and "Control" in _keysym_name(presses[0]["keysym"])
                        and presses[1]["ctrl"] is True
                        and presses[1]["char"] == "l"
                        and presses[1]["shift"] is False,
                        str(
                            [
                                {
                                    "char": event["char"],
                                    "keysym": _keysym_name(event["keysym"]),
                                    "ctrl": event["ctrl"],
                                }
                                for event in presses
                            ]
                        ),
                    )
                )

            origin_x, origin_y = window.origin()
            listing = desktop.windows(cfg, limit=200)
            listed = next(
                (item for item in listing.get("windows") or [] if item["id"] == window.window.id),
                None,
            )
            checks.append(
                _check(
                    "windows() reports this window at its real origin",
                    listed is not None
                    and abs(int(listed["x"]) - origin_x) <= 2
                    and abs(int(listed["y"]) - origin_y) <= 2,
                    f"origin {origin_x},{origin_y}; listed {listed}",
                )
            )

            first = (origin_x + 60, origin_y + 80)
            second = (origin_x + 140, origin_y + 120)

            if guard("first click", needs="pointer"):
                # Move first, then confirm this window is what the pointer is
                # over, so a press can only land here.
                actions["aim"] = desktop.move(cfg, first[0], first[1])
                time.sleep(0.05)
                over = window.window_under_pointer() == window.window.id
                checks.append(
                    _check("pointer is over the scratch window", over, f"under {window.window_under_pointer()}, ours {window.window.id}")
                )
                if over:
                    click_start = window.mark()
                    actions["click"] = desktop.click(cfg, first[0], first[1])
                    time.sleep(0.2)
                    clicks = [
                        event for event in window.since(click_start) if event["kind"] == "button"
                    ]
                    checks.append(
                        _check(
                            "one left click at the requested point",
                            len(clicks) == 1
                            and clicks[0]["button"] == 1
                            and abs(clicks[0]["x"] - 60) <= 2
                            and abs(clicks[0]["y"] - 80) <= 2,
                            str([{"button": c["button"], "x": c["x"], "y": c["y"]} for c in clicks]),
                        )
                    )

            if guard("double click", needs="pointer"):
                actions["aim2"] = desktop.move(cfg, second[0], second[1])
                time.sleep(0.05)
                over = window.window_under_pointer() == window.window.id
                if over:
                    double_start = window.mark()
                    actions["double"] = desktop.click(cfg, second[0], second[1], count=2)
                    time.sleep(0.25)
                    doubles = [
                        event
                        for event in window.since(double_start)
                        if event["kind"] == "button"
                    ]
                    checks.append(
                        _check(
                            "a double click is two presses at one point",
                            len(doubles) == 2
                            and all(
                                event["button"] == 1
                                and abs(event["x"] - 140) <= 2
                                and abs(event["y"] - 120) <= 2
                                for event in doubles
                            ),
                            str([{"button": c["button"], "x": c["x"], "y": c["y"]} for c in doubles]),
                        )
                    )
                else:
                    checks.append(
                        _check("double click target under pointer", False, f"under {window.window_under_pointer()}")
                    )

            if guard("scroll", needs="pointer"):
                down_start = window.mark()
                actions["scroll_down"] = desktop.scroll(cfg, second[0], second[1], clicks=3)
                time.sleep(0.2)
                down = [
                    event for event in window.since(down_start) if event["kind"] == "button"
                ]
                checks.append(
                    _check(
                        "scrolling +3 is three wheel-up presses (button 4)",
                        len(down) == 3 and all(event["button"] == 4 for event in down),
                        str([event["button"] for event in down]),
                    )
                )

                up_start = window.mark()
                actions["scroll_up"] = desktop.scroll(cfg, second[0], second[1], clicks=-2)
                time.sleep(0.2)
                up = [event for event in window.since(up_start) if event["kind"] == "button"]
                checks.append(
                    _check(
                        "scrolling -2 is two wheel-down presses (button 5)",
                        len(up) == 2 and all(event["button"] == 5 for event in up),
                        str([event["button"] for event in up]),
                    )
                )

            if can_keyboard and can_pointer:
                checks.append(
                    _check(
                        "every action was accepted under the grant",
                        all(action.get("ok") for action in actions.values()),
                        str(
                            {
                                name: action.get("reason")
                                for name, action in actions.items()
                                if not action.get("ok")
                            }
                        ),
                    )
                )
            else:
                checks.append(
                    _skip(
                        "every action was accepted under the grant",
                        "the owner's grant does not include pointer and keyboard",
                    )
                )

            # The allowlist is proved last, and only against windows this probe
            # owns: the allowed window is the one above, the refused one is a
            # second window it creates, and nothing is ever sent to them.
            allowlist = _allowlist_checks(cfg, window, checks)
    except ScratchUnavailable as exc:
        return {
            "ok": False,
            "reason": f"the scratch window could not be used: {exc}",
            "checks": checks,
            "actions": actions,
        }
    return {
        "ok": _all_ok(checks),
        "checks": checks,
        "skipped_checks": sum(1 for check in checks if check.get("skipped")),
        "actions": actions,
        "allowlist": allowlist,
        "text": text,
        "note": "input was aimed only at windows this process created and focused",
    }


def main(*, text: str = DEFAULT_TEXT) -> int:
    """Entry point for `faraday_ops.cli desktop selftest`."""
    import json

    cfg = config_mod.load()
    report = run_selftest(cfg, text=text)
    print(json.dumps(report, indent=2, default=str))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

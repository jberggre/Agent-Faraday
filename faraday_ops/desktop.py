"""The owner's hands, on loan: screen, pointer and keyboard behind one grant.

Faraday may look at the screen and drive the pointer and keyboard *as the owner*
— click a window, type into a box, press a shortcut. That is the most dangerous
capability in this repository, so it is not a setting that is simply on:

* **Deny by default.** Every action needs a live grant. A grant is created by the
  owner only — `faraday desktop grant --minutes 10 --reason "fix the invoice"`,
  or `/desktop 10m fix the invoice` from an allowlisted Telegram user. It names
  a reason, expires, and can be revoked. Nothing in this module ever creates one
  for itself.
* **A grant can be narrowed.** It may name `scopes` — `see`, `pointer`,
  `keyboard`, `window` — and `windows` (a title/class substring or `id:<n>`); an
  action outside either is refused. A grant with neither is unscoped, which is
  the default and what every grant written before they existed means.
* **The STOP file stops it.** Same kill switch as the daemon, checked per action.
* **A locked session refuses input.** A lock screen is a password prompt; typing
  into it is the one mistake that cannot be taken back. An unknown lock state
  refuses input too (the `sensors.py` rule).
* **A password field refuses typing.** The focused window's title is checked
  against `desktop.deny_title_pattern`; a match refuses `type` and `key`. If the
  focus cannot be identified, the window has no readable title, or Caps Lock is
  on, typing is refused too: a character typed into the wrong box, or in the
  wrong case, cannot be taken back.
* **A rate limit** stops a runaway loop from machine-gunning the desktop.
* **Every action is journalled**, allowed or refused, with the grant id, so the
  record answers "what did it do while I was away".
* **Screenshots never leave this disk.** Nothing here uploads; there is no code
  path that sends an image anywhere.

The X11 backend is `python-xlib` (XTEST for input, the MIT-SCREEN-SAVER
extension for idle time). No root, no system packages, no daemon. `scrot` is used
for capture when present, with a pure-Xlib `get_image` fallback.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import desktop_backend
from . import journal as journal_mod
from .stamps import parse_stamp as _stamp

GRANTS_NAME = "desktop_grants.json"
CAPTURE_DIR = "desktop"
DEFAULT_MAX_MINUTES = 30.0
HARD_MAX_MINUTES = 240.0
DEFAULT_RATE = 120
GRANT_HISTORY = 50
MAX_WINDOW_RULES = 20
SETTLE_S = 0.03

DENY_TITLE = re.compile(
    r"password|passphrase|unlock|keyring|authenticat|sign in|log in|log-in|sudo|polkit",
    re.IGNORECASE,
)

# What a grant can be issued for. A grant with no scopes is unscoped, which is
# the default and what every grant written before scopes existed means.
SCOPES = {
    "see": "a capture of the screen",
    "pointer": "move, click, scroll and drag",
    "keyboard": "type and key",
    "window": "raise and focus a window",
}
ACTION_SCOPES = {
    "screenshot": "see",
    "move": "pointer",
    "click": "pointer",
    "scroll": "pointer",
    "drag": "pointer",
    "type": "keyboard",
    "key": "keyboard",
    "focus_window": "window",
}

# `+`-separated combos, lower-case. Names are X keysym names where they differ.
MODIFIERS = {
    "ctrl": "Control_L",
    "control": "Control_L",
    "shift": "Shift_L",
    "alt": "Alt_L",
    "meta": "Alt_L",
    "super": "Super_L",
    "win": "Super_L",
}
KEYS = {
    "enter": "Return",
    "return": "Return",
    "tab": "Tab",
    "esc": "Escape",
    "escape": "Escape",
    "space": "space",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "Page_Up",
    "pagedown": "Page_Down",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "menu": "Menu",
    "print": "Print",
}
# Characters whose X keysym name is not the character itself.
CHARS = {
    " ": "space",
    "\t": "Tab",
    "\n": "Return",
    "-": "minus",
    "_": "underscore",
    "=": "equal",
    "+": "plus",
    "/": "slash",
    "\\": "backslash",
    ".": "period",
    ",": "comma",
    ";": "semicolon",
    ":": "colon",
    "'": "apostrophe",
    '"': "quotedbl",
    "[": "bracketleft",
    "]": "bracketright",
    "{": "braceleft",
    "}": "braceright",
    "(": "parenleft",
    ")": "parenright",
    "@": "at",
    "#": "numbersign",
    "$": "dollar",
    "%": "percent",
    "^": "asciicircum",
    "&": "ampersand",
    "*": "asterisk",
    "!": "exclam",
    "?": "question",
    "<": "less",
    ">": "greater",
    "|": "bar",
    "~": "asciitilde",
    "`": "grave",
}


class DesktopUnavailable(RuntimeError):
    """No display, no python-xlib, or no way to read the screen."""


# --------------------------------------------------------------------------
# Paths and grants
# --------------------------------------------------------------------------
def grants_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else config_mod.data_dir(cfg) / GRANTS_NAME


def capture_dir(cfg: dict[str, Any]) -> Path:
    chosen = str(config_mod.get(cfg, "desktop", "capture_dir", default="") or CAPTURE_DIR)
    root = Path(chosen)
    return root if root.is_absolute() else config_mod.data_dir(cfg) / root


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def load_grants(
    cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None
) -> dict[str, Any]:
    try:
        parsed = json.loads(grants_path(cfg, path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": 1, "grants": []}
    if not isinstance(parsed, dict) or not isinstance(parsed.get("grants"), list):
        return {"version": 1, "grants": []}
    return parsed


def save_grants(
    cfg: dict[str, Any], payload: dict[str, Any], *, path: str | os.PathLike[str] | None = None
) -> Path:
    target = grants_path(cfg, path)
    payload["grants"] = list(payload.get("grants") or [])[-GRANT_HISTORY:]
    _atomic_json(target, payload)
    return target


def max_minutes(cfg: dict[str, Any]) -> float:
    configured = float(
        config_mod.get(cfg, "desktop", "grant_max_minutes", default=DEFAULT_MAX_MINUTES)
    )
    return max(1.0, min(configured, HARD_MAX_MINUTES))


def enabled(cfg: dict[str, Any]) -> bool:
    return bool(config_mod.get(cfg, "desktop", "enabled", default=True))


def _normalize_scopes(value: Any) -> tuple[list[str], str]:
    """(scopes, why not). Empty is not an error: unscoped is the default."""
    if value is None:
        return [], ""
    if isinstance(value, str):
        parts = [part for part in re.split(r"[,\s]+", value.strip()) if part]
    else:
        try:
            parts = [str(item) for item in value]
        except TypeError:
            return [], f"cannot read {value!r} as scopes"
    chosen: list[str] = []
    for part in parts:
        name = part.strip().lower()
        if not name:
            continue
        if name not in SCOPES:
            return [], f"unknown scope {name!r}; the scopes are {', '.join(SCOPES)}"
        if name not in chosen:
            chosen.append(name)
    return chosen, ""


def _normalize_windows(value: Any) -> tuple[list[str], str]:
    """(window rules, why not). A rule is a title/class substring or `id:<n>`."""
    if value is None:
        return [], ""
    parts = [value] if isinstance(value, str) else None
    if parts is None:
        try:
            parts = [str(item) for item in value]
        except TypeError:
            return [], f"cannot read {value!r} as window rules"
    chosen: list[str] = []
    for part in parts:
        text = " ".join(str(part).split())
        if not text:
            continue
        if len(text) > 120:
            return [], f"window rule {text[:20]!r}… is longer than 120 characters"
        if text[:3].lower() == "id:":
            digits = text[3:].strip()
            if not digits.isdigit():
                return [], f"window id rule {text!r} needs a number after `id:`"
            text = f"id:{int(digits)}"
        if text not in chosen:
            chosen.append(text)
    if len(chosen) > MAX_WINDOW_RULES:
        return [], f"{len(chosen)} window rules is more than {MAX_WINDOW_RULES}"
    return chosen, ""


def grant(
    cfg: dict[str, Any],
    minutes: float,
    reason: str,
    *,
    actor: str = "cli",
    scopes: Any = None,
    windows: Any = None,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Create a time-boxed grant. Only the owner calls this, and it says why.

    `scopes` narrows what the grant may do at all and `windows` narrows which
    windows may receive input. Both are optional: a grant with neither is
    unscoped, exactly as before they existed.
    """
    moment = now or datetime.now(UTC)
    text = str(reason or "").strip()
    if not text:
        return {
            "ok": False,
            "reason": "a grant needs a reason; it is the record of what you asked for",
        }
    if not enabled(cfg):
        return {"ok": False, "reason": "desktop.enabled is false in config"}
    try:
        span = float(minutes)
    except (TypeError, ValueError):
        return {"ok": False, "reason": f"cannot read {minutes!r} as minutes"}
    ceiling = max_minutes(cfg)
    if span <= 0:
        return {"ok": False, "reason": "a grant must last longer than nothing"}
    span = min(span, ceiling)
    scope_list, bad_scope = _normalize_scopes(scopes)
    if bad_scope:
        return {"ok": False, "reason": bad_scope}
    window_rules, bad_window = _normalize_windows(windows)
    if bad_window:
        return {"ok": False, "reason": bad_window}
    payload = load_grants(cfg, path=path)
    record = {
        "id": f"dg-{moment.strftime('%Y%m%dT%H%M%S')}-{len(payload['grants']) + 1}",
        "issued_at": moment.isoformat(),
        "expires_at": (moment + timedelta(minutes=span)).isoformat(),
        "minutes": span,
        "reason": text,
        "actor": str(actor),
        "scopes": scope_list,
        "windows": window_rules,
        "revoked_at": None,
        "actions": 0,
        "recent": [],
    }
    payload["grants"].append(record)
    save_grants(cfg, payload, path=path)
    _journal(
        cfg,
        {
            "at": moment.isoformat(),
            "event": "desktop_grant",
            "grant": record["id"],
            "minutes": span,
            "reason": text,
            "actor": record["actor"],
            "scopes": scope_list,
            "windows": window_rules,
        },
    )
    from . import desktop_banner

    try:
        banner_answer = (
            desktop_banner.start(cfg, path=path) if path is not None else desktop_banner.start(cfg)
        )
    except Exception as error:  # noqa: BLE001
        banner_answer = "not shown: " + str(error)
    return {
        "ok": True,
        "grant": record,
        "capped": span < float(minutes),
        "ceiling_minutes": ceiling,
        "banner": banner_answer,
    }


def revoke(
    cfg: dict[str, Any],
    *,
    actor: str = "cli",
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
    grant_id: str | None = None,
) -> dict[str, Any]:
    moment = now or datetime.now(UTC)
    payload = load_grants(cfg, path=path)
    revoked: list[str] = []
    for record in payload["grants"]:
        if record.get("revoked_at"):
            continue
        if grant_id and record.get("id") != grant_id:
            continue
        record["revoked_at"] = moment.isoformat()
        record["revoked_by"] = str(actor)
        revoked.append(str(record.get("id")))
    if revoked:
        save_grants(cfg, payload, path=path)
        _journal(
            cfg,
            {
                "at": moment.isoformat(),
                "event": "desktop_revoke",
                "grants": revoked,
                "actor": str(actor),
            },
        )
    return {"ok": True, "revoked": revoked}


def active_grant(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    moment = now or datetime.now(UTC)
    for record in reversed(load_grants(cfg, path=path)["grants"]):
        if record.get("revoked_at"):
            continue
        issued = _stamp(record.get("issued_at"))
        expires = _stamp(record.get("expires_at"))
        if issued is None or expires is None:
            continue
        if issued <= moment < expires:
            return record
    return None


def _backend() -> Any:
    return desktop_backend.current()


def _journal(cfg: dict[str, Any], record: dict[str, Any]) -> None:
    if record.get("event") in ("desktop_action", "desktop_refused"):
        try:
            record.setdefault("backend", _backend().name)
        except DesktopUnavailable:
            record.setdefault("backend", "")
    journal_mod.append(cfg, record)


def _run(backend: Any, call: Any, *args: Any, **kwargs: Any) -> tuple[Any, str]:
    """Do one backend action. (result, "") or (None, why); always lets go after."""
    try:
        return call(*args, **kwargs), ""
    except (DesktopUnavailable, OSError, ValueError) as exc:
        return None, str(exc)
    finally:
        with suppress(Exception):
            backend.release_all()


def _rate(cfg: dict[str, Any]) -> int:
    return int(config_mod.get(cfg, "desktop", "max_actions_per_minute", default=DEFAULT_RATE))


def _authorize(
    cfg: dict[str, Any],
    action: str,
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
    input_action: bool = True,
) -> tuple[dict[str, Any] | None, str]:
    """The one gate. Returns (grant, "") or (None, why not). Audits refusals."""
    moment = now or datetime.now(UTC)
    if not enabled(cfg):
        return None, "desktop.enabled is false in config"
    if (config_mod.data_dir(cfg) / "STOP").exists():
        return None, "the STOP file is present"
    record = active_grant(cfg, now=moment, path=path)
    if record is None:
        return None, (
            "no desktop grant: ask the owner for one "
            "(`faraday desktop grant --minutes 10 --reason '...'`)"
        )
    scope = ACTION_SCOPES.get(action)
    allowed = [str(name) for name in record.get("scopes") or [] if str(name).strip()]
    if scope and allowed and scope not in allowed:
        return None, (
            f"this grant is scoped to {', '.join(allowed)}; {action} needs {scope}"
        )
    try:
        _backend()
    except DesktopUnavailable as exc:
        return None, str(exc)
    if input_action:
        locked = lock_state(cfg)
        if locked is True:
            return None, "the session is locked; unlock it first"
        if locked is None:
            return None, "cannot tell whether the session is locked; refusing input"
    recent = []
    for stamp in record.get("recent") or []:
        when = _stamp(stamp)
        if when is not None and (moment - when).total_seconds() < 60.0:
            recent.append(when)
    limit = _rate(cfg)
    if len(recent) >= limit:
        return None, f"{len(recent)} actions in the last minute (limit {limit})"
    return record, ""


def _note_action(
    cfg: dict[str, Any],
    record: dict[str, Any],
    *,
    now: datetime,
    path: str | os.PathLike[str] | None = None,
) -> None:
    """Count the action against the grant and its rate window, and persist it."""
    moment = now or datetime.now(UTC)
    payload = load_grants(cfg, path=path)
    for item in payload["grants"]:
        if item.get("id") != record.get("id"):
            continue
        item["actions"] = int(item.get("actions") or 0) + 1
        recent: list[str] = []
        for stamp in item.get("recent") or []:
            when = _stamp(stamp)
            if when is not None and (moment - when).total_seconds() < 60.0:
                recent.append(str(stamp))
        recent.append(moment.isoformat())
        item["recent"] = recent[-_rate(cfg) * 2 :]
        record["actions"] = item["actions"]
        record["recent"] = item["recent"]
        break
    save_grants(cfg, payload, path=path)


def _refuse(
    cfg: dict[str, Any], action: str, reason: str, *, now: datetime | None = None
) -> dict[str, Any]:
    moment = now or datetime.now(UTC)
    _journal(
        cfg,
        {"at": moment.isoformat(), "event": "desktop_refused", "action": action, "reason": reason},
    )
    return {"ok": False, "action": action, "reason": reason}


def _allow(
    cfg: dict[str, Any],
    action: str,
    record: dict[str, Any],
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
    detail: Any = None,
) -> dict[str, Any]:
    moment = now or datetime.now(UTC)
    _note_action(cfg, record, now=moment, path=path)
    _journal(
        cfg,
        {
            "at": moment.isoformat(),
            "event": "desktop_action",
            "action": action,
            "grant": record.get("id"),
            "actor": record.get("actor"),
            "detail": detail,
        },
    )
    return {"ok": True, "action": action, "grant": record.get("id")}


# --------------------------------------------------------------------------
# The display
# --------------------------------------------------------------------------
def _xlib() -> Any:
    try:
        from Xlib import display as xdisplay
    except ImportError as exc:  # pragma: no cover - exercised by the capability report
        raise DesktopUnavailable(
            "python-xlib is not installed; `pip install python-xlib` (pure Python, no root)"
        ) from exc
    return xdisplay


def _protocol_errors() -> tuple[type[BaseException], ...]:
    """The X protocol errors that mean "this action did not happen".

    Imported lazily because the whole X backend is optional; an empty tuple is a
    valid `except` target and simply never matches.
    """
    try:
        from Xlib import error as xerror
    except ImportError:  # pragma: no cover - only when python-xlib is absent
        return ()
    return (xerror.XError, xerror.DisplayError)


@contextmanager
def _display() -> Iterator[Any]:
    from .desktop_backend import refuse_if_real_desktop_is_off

    refuse_if_real_desktop_is_off()
    if not os.environ.get("DISPLAY"):
        raise DesktopUnavailable("DISPLAY is not set; there is no X server to talk to")
    xdisplay = _xlib()
    try:
        display = xdisplay.Display()
    except Exception as exc:
        raise DesktopUnavailable(f"cannot open display {os.environ.get('DISPLAY')}: {exc}") from exc
    try:
        try:
            yield display
        except _protocol_errors() as exc:
            # A window that vanished mid-action, or a server that went away, is
            # a refused action to journal — not a traceback out of the CLI.
            raise DesktopUnavailable(f"the X server refused the request: {exc}") from exc
    finally:
        try:
            display.close()
        except Exception:  # noqa: BLE001, S110 - closing a dead connection is not an error
            pass


def _xtest(display: Any) -> Any:
    from .desktop_backend import refuse_if_real_desktop_is_off

    refuse_if_real_desktop_is_off()
    from Xlib.ext import xtest

    if not display.has_extension("XTEST"):
        raise DesktopUnavailable("this X server has no XTEST extension; input is unavailable")
    return xtest


def _screensaver_idle(display: Any) -> int | None:
    """Idle milliseconds from MIT-SCREEN-SAVER; None when the extension is deaf."""
    try:
        from Xlib.ext import screensaver
    except ImportError:  # pragma: no cover
        return None
    root = display.screen().root
    # `query_info` is a Drawable method in python-xlib: the drawable is `self`.
    attempts = (
        lambda: screensaver.query_info(root),
        lambda: root.screensaver_query_info(),
    )
    for attempt in attempts:
        try:
            info = attempt()
        except Exception:  # noqa: BLE001, S112 - try the next calling convention
            continue
        for attribute in ("idle", "ms_since_user_input", "ms_until_blank"):
            value = getattr(info, attribute, None)
            if isinstance(value, int) and value >= 0:
                return value
    return None


def idle_ms() -> tuple[int | None, str]:
    """How long since the owner touched this desktop. Unknown is `(None, why)`."""
    try:
        with _display() as display:
            idle = _screensaver_idle(display)
        if idle is not None:
            return idle, ""
        detail = "the screen-saver extension did not report idle time"
    except DesktopUnavailable as exc:
        detail = str(exc)
    binary = shutil.which("xprintidle")
    if binary:
        try:
            result = subprocess.run(
                [binary], capture_output=True, text=True, timeout=5, check=False
            )
            text = (result.stdout or "").strip()
            if result.returncode == 0 and text.isdigit():
                return int(text), ""
            detail = f"xprintidle exit {result.returncode}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            detail = f"xprintidle failed: {exc}"
    return None, detail


def lock_state(cfg: dict[str, Any]) -> bool | None:
    """True locked, False unlocked, None unknown. Never guesses."""
    del cfg
    return _backend().lock_state()


def _loginctl_lock_state() -> bool | None:
    """The X11 answer: systemd's `LockedHint` for this session."""
    binary = shutil.which("loginctl")
    if not binary:
        return None
    session = os.environ.get("XDG_SESSION_ID", "").strip()
    candidates = [session] if session else []
    if not candidates:
        try:
            listed = subprocess.run(
                [binary, "list-sessions", "--no-legend"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            user = os.environ.get("USER", "") or os.environ.get("LOGNAME", "")
            # Columns are `SESSION UID USER SEAT TTY [STATE ...]`; the display
            # session is the active one, which is the one that can be locked.
            rows: list[tuple[str, str]] = []
            for line in (listed.stdout or "").splitlines():
                parts = line.split()
                if len(parts) < 3:
                    continue
                if user and user not in parts[1:3]:
                    continue
                state = "active" if "active" in parts else ("online" if "online" in parts else "")
                rows.append((parts[0], state))
            rows.sort(key=lambda row: 0 if row[1] == "active" else 1)
            candidates = [row[0] for row in rows]
        except (OSError, subprocess.TimeoutExpired):
            return None
    for name in candidates[:3]:
        try:
            result = subprocess.run(
                [binary, "show-session", name, "-p", "LockedHint"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        for line in (result.stdout or "").splitlines():
            if line.strip() == "LockedHint=yes":
                return True
            if line.strip() == "LockedHint=no":
                return False
    return None


def capabilities(cfg: dict[str, Any]) -> dict[str, Any]:
    """What this session can actually do, said plainly."""
    report: dict[str, Any] = {
        "enabled": enabled(cfg),
        "session": os.environ.get("XDG_SESSION_TYPE") or ("x11" if os.environ.get("DISPLAY") else ""),
        "display": os.environ.get("DISPLAY", ""),
        "xlib": False,
        "xtest": False,
        "scrot": shutil.which("scrot") or "",
        "python": "",
        "locked": lock_state(cfg),
        "notes": [],
        "backend": "",
        "permissions": {},
        "fix": None,
    }
    try:
        import Xlib

        report["xlib"] = True
        report["python"] = str(getattr(Xlib, "__version__", ""))
    except ImportError:
        report["notes"].append("python-xlib is missing: input and window listing are unavailable")
    try:
        with _display() as display:
            screen = display.screen()
            report["size"] = [screen.width_in_pixels, screen.height_in_pixels]
            report["xtest"] = bool(display.has_extension("XTEST"))
            report["screensaver"] = bool(display.has_extension("MIT-SCREEN-SAVER"))
    except DesktopUnavailable as exc:
        report["notes"].append(str(exc))
    report["available"] = bool(report["xlib"] and report["xtest"])
    idle, why = idle_ms()
    report["idle_ms"] = idle
    if idle is None:
        report["notes"].append(f"idle time unknown: {why}")
    
    # Add backend info
    try:
        backend = desktop_backend.current()
        report["backend"] = backend.name
        report["permissions"] = backend.permissions()
        report["fix"] = desktop_backend.setup_hint(sys.platform, report["permissions"])
    except Exception as exc:  # noqa: BLE001
        report["notes"].append(f"backend info unavailable: {exc}")
    
    return report


# --------------------------------------------------------------------------
# Seeing
# --------------------------------------------------------------------------
def _active_window(display: Any) -> int | None:
    from Xlib import X

    root = display.screen().root
    try:
        prop = root.get_full_property(display.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
    except Exception:  # noqa: BLE001
        return None
    if prop is None or not prop.value:
        return None
    value = int(prop.value[0])
    return value or None


def absolute_origin(window: Any, display: Any) -> tuple[int, int]:
    """A window's client-area origin in root coordinates.

    `translate_coords` in python-xlib treats the *receiver* as the destination:
    `window.translate_coords(root, 0, 0)` returns the root's origin expressed in
    the window's frame, which is the negative of what is wanted. Ask the root for
    the window's corner instead; `xwininfo` agrees.
    """
    # `window.display` is the protocol layer, not the object with `screen()`.
    root = display.screen().root
    translated = root.translate_coords(window, 0, 0)
    return int(translated.x), int(translated.y)


def _window_info(display: Any, window: Any) -> dict[str, Any] | None:
    try:
        geometry = window.get_geometry()
        title = ""
        try:
            title = window.get_wm_name() or ""
        except Exception:  # noqa: BLE001 - dead or undecorated windows
            title = ""
        klass = ""
        try:
            wm_class = window.get_wm_class()
            klass = wm_class[1] if wm_class and len(wm_class) > 1 else (wm_class[0] if wm_class else "")
        except Exception:  # noqa: BLE001
            klass = ""
        mapped = window.get_attributes().map_state
    except Exception:  # noqa: BLE001 - a window can vanish between calls
        return None
    from Xlib import X

    if mapped != X.IsViewable:
        return None
    width, height = int(geometry.width), int(geometry.height)
    if width <= 0 or height <= 0:
        return None
    origin_x, origin_y = absolute_origin(window, display)
    return {
        "id": int(window.id),
        "title": str(title)[:200],
        "class": str(klass)[:80],
        "x": origin_x,
        "y": origin_y,
        "w": width,
        "h": height,
    }


def windows(cfg: dict[str, Any], *, limit: int = 60) -> dict[str, Any]:
    """The mapped windows, front-ish first, with the focused one marked."""
    backend = _backend()
    if backend.name != "x11":
        found = [dict(item, **{"class": item["app"]}) for item in backend.windows(limit)]
        return {"ok": True, "windows": found, "focused": next((w["id"] for w in found if w["focused"]), None)}
    from Xlib import X

    try:
        with _display() as display:
            root = display.screen().root
            ids: list[int] = []
            try:
                prop = root.get_full_property(
                    display.intern_atom("_NET_CLIENT_LIST"), X.AnyPropertyType
                )
                if prop is not None:
                    ids = [int(value) for value in prop.value]
            except Exception:  # noqa: BLE001 - no EWMH: fall back to the tree
                ids = []
            if not ids:
                ids = [int(child.id) for child in root.query_tree().children]
            active = _active_window(display)
            found: list[dict[str, Any]] = []
            for window_id in ids[-limit * 2 :]:
                try:
                    window = display.create_resource_object("window", window_id)
                except Exception:  # noqa: BLE001, S112 - the window vanished between calls
                    continue
                info = _window_info(display, window)
                if info is None:
                    continue
                info["focused"] = bool(active and info["id"] == active)
                found.append(info)
            found.sort(key=lambda item: (item["y"], item["x"]))
            return {"ok": True, "windows": found[:limit], "focused": active}
    except DesktopUnavailable as exc:
        return {"ok": False, "windows": [], "focused": None, "reason": str(exc)}


def windows_above(cfg: dict[str, Any], window_id: int) -> list[tuple[int, int, int, int]] | None:
    """Return viewable window rectangles stacked above a client, or None if uncertain."""
    del cfg
    if (backend := _backend()).name != "x11":
        return backend.above(int(window_id))
    from Xlib import X

    try:
        with _display() as display:
            root = display.screen().root
            prop = root.get_full_property(
                display.intern_atom("_NET_CLIENT_LIST_STACKING"), X.AnyPropertyType
            )
            if prop is None or not prop.value:
                return None
            stacking = [int(value) for value in prop.value]
            target = display.create_resource_object("window", int(window_id))
            top = target
            visited: set[int] = set()
            while int(top.id) not in visited:
                visited.add(int(top.id))
                tree = top.query_tree()
                parent = tree.parent
                if parent is None:
                    return None
                if int(parent.id) == int(root.id):
                    break
                top = parent
            else:
                return None
            try:
                target_index = stacking.index(int(window_id))
            except ValueError:
                return None
            root_children = list(root.query_tree().children)
            try:
                target_tree_index = next(
                    index for index, child in enumerate(root_children)
                    if int(child.id) == int(top.id)
                )
            except StopIteration:
                return None

            rectangles: list[tuple[int, int, int, int]] = []
            seen: set[int] = set()
            for candidate_id in stacking[target_index + 1 :]:
                if int(candidate_id) in seen:
                    continue
                seen.add(int(candidate_id))
                candidate = display.create_resource_object("window", int(candidate_id))
                attributes = candidate.get_attributes()
                if attributes.map_state != X.IsViewable:
                    continue
                info = _window_info(display, candidate)
                if info is None:
                    return None
                rectangles.append((info["x"], info["y"], info["w"], info["h"]))

            for candidate in root_children[target_tree_index + 1 :]:
                candidate_id = int(candidate.id)
                if candidate_id in seen:
                    continue
                attributes = candidate.get_attributes()
                window_class = getattr(
                    attributes, "_class", getattr(attributes, "win_class", None)
                )
                if window_class is None:
                    return None
                if (
                    attributes.map_state != X.IsViewable
                    or not attributes.override_redirect
                    or window_class != X.InputOutput
                ):
                    continue
                info = _window_info(display, candidate)
                if info is None:
                    return None
                rectangles.append((info["x"], info["y"], info["w"], info["h"]))
            return rectangles
    except Exception:  # noqa: BLE001 - unknown stacking order must fail closed
        return None


def focused_window(cfg: dict[str, Any]) -> dict[str, Any] | None:
    listing = windows(cfg, limit=200)
    for item in listing.get("windows") or []:
        if item.get("focused"):
            return item
    return None


def _denied_title(cfg: dict[str, Any]) -> str:
    return str(
        config_mod.get(
            cfg,
            "desktop",
            "deny_title_pattern",
            default=DENY_TITLE.pattern,
        )
        or ""
    )


def _window_labels(window: Any, depth: int = 8) -> tuple[str, str]:
    """The nearest `WM_NAME` and `WM_CLASS` on the window or its ancestors.

    Toolkits often set the title on the top-level frame and focus a child, so
    walking up is what makes the password guard see the dialog's real title and
    what lets a window allowlist match a class the focused widget does not carry.
    """
    title = ""
    klass = ""
    for _ in range(depth):
        if window is None:
            break
        if not title:
            try:
                title = str(window.get_wm_name() or "")
            except Exception:  # noqa: BLE001 - a dead window is an empty title
                title = ""
        if not klass:
            try:
                wm_class = window.get_wm_class()
                klass = str(
                    wm_class[1]
                    if wm_class and len(wm_class) > 1
                    else (wm_class[0] if wm_class else "")
                )
            except Exception:  # noqa: BLE001 - undecorated windows carry none
                klass = ""
        if title and klass:
            break
        try:
            window = window.query_tree().parent
        except Exception:  # noqa: BLE001
            break
    return title[:200], klass[:80]


def _window_title(window: Any, depth: int = 8) -> str:
    return _window_labels(window, depth)[0]


def _focused_window(cfg: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """(window, why) for the window that will receive typing. Fails closed.

    This asks the server for the input focus directly instead of trusting the
    EWMH client list: a modal dialog, a full-screen game or an override-redirect
    prompt may not be in `_NET_CLIENT_LIST`, and the earlier code treated that
    as "no password prompt" and typed anyway.
    """
    if (backend := _backend()).name != "x11":
        info = backend.focused()
        if info is None:
            return None, "cannot tell which window has input focus; refusing to type blind"
        return {"id": info["id"], "title": info["title"], "class": info["app"]}, ""
    try:
        with _display() as display:
            focus = display.get_input_focus().focus
            window_id = int(getattr(focus, "id", 0) or 0)
            if window_id <= 1:
                return None, "cannot tell which window has input focus; refusing to type blind"
            title, klass = _window_labels(focus)
            return {"id": window_id, "title": title, "class": klass}, ""
    except DesktopUnavailable as exc:
        return None, str(exc)


def _caps_lock_state() -> bool | None:
    """True/False from the server's modifier state; None when it cannot be read.

    With Caps Lock on, a plain `h` produces `H`, so every letter typed would have
    the wrong case while the module still reported success.
    """
    try:
        from Xlib import X

        with _display() as display:
            mask = int(display.screen().root.query_pointer().mask)
        return bool(mask & X.LockMask)
    except DesktopUnavailable:
        return None
    except Exception:  # noqa: BLE001 - an unreadable state is "unknown", not "off"
        return None


def _window_rules(record: dict[str, Any]) -> list[str]:
    return [str(entry).strip() for entry in record.get("windows") or [] if str(entry).strip()]


def _window_permitted(record: dict[str, Any], window: dict[str, Any] | None) -> str:
    """`""` when this grant allows that window, otherwise why not.

    No rules means unscoped, which permits everything. With rules, an
    unidentifiable target is a refusal: the allowlist is a boundary, and a
    boundary that disappears when the target is unknown is not one.
    """
    rules = _window_rules(record)
    if not rules:
        return ""
    if not window:
        return "this grant names windows, and the target window could not be identified"
    for rule in rules:
        if rule[:3].lower() == "id:":
            try:
                wanted = int(rule[3:])
            except ValueError:
                continue
            if int(window.get("id") or 0) == wanted:
                return ""
            continue
        lowered = rule.lower()
        if lowered in str(window.get("title") or "").lower():
            return ""
        if lowered in str(window.get("class") or "").lower():
            return ""
    label = str(window.get("title") or window.get("class") or "untitled")
    return f"window {label!r} (id {window.get('id')}) is outside this grant's window allowlist"


def _window_at(cfg: dict[str, Any], x: int, y: int) -> tuple[dict[str, Any] | None, str]:
    """The client window under a screen point, or (None, why).

    Under a reparenting window manager the pointer's child is the frame, which
    carries neither the title nor the class a rule is matched against, so the
    frame's children are checked for the client. `x` and `y` are the point the
    caller is about to act on; resolution itself is the server's answer, because
    that is where a click is delivered.
    """
    listing = windows(cfg, limit=200)
    if not listing.get("ok"):
        return None, str(listing.get("reason") or "cannot list windows")
    mapped = {int(item["id"]): item for item in listing.get("windows") or []}
    children: list[int] = []
    try:
        # The frame lookup needs a live connection: `query_tree` is a round trip,
        # and reading it after the `with` block closes the display silently
        # yields no children, which would turn every frame into a refusal.
        with _display() as display:
            child = display.screen().root.query_pointer().child
            under = int(getattr(child, "id", 0) or 0)
            if not under:
                # The server says the pointer is over the root: no client is there.
                return None, "nothing but the desktop is under that point"
            if under in mapped:
                return mapped[under], ""
            try:
                children = [int(candidate.id) for candidate in child.query_tree().children]
            except Exception:  # noqa: BLE001 - a frame that vanished mid-call
                children = []
    except DesktopUnavailable as exc:
        return None, str(exc)
    for candidate in children:
        if candidate in mapped:
            return mapped[candidate], ""
    # No geometry guess here. An override-redirect popup, a menu, a tooltip or an
    # always-on-top helper sits above the client list and receives the click
    # instead of whatever merely covers those pixels, so "the smallest window
    # containing the point" can name a window the grant allows while the event
    # is delivered somewhere else. The server's answer is the only one that
    # matches delivery; when it cannot be mapped to a listed client, refuse.
    return None, (
        f"the window manager does not list the window under that point (id {under}); "
        "refusing rather than guessing"
    )


def _pointer_target(
    cfg: dict[str, Any], record: dict[str, Any], x: int, y: int
) -> tuple[dict[str, Any] | None, str]:
    """The window a pointer action at (x, y) reaches, or why it may not happen.

    Only asked when the grant names windows: an unscoped grant pays nothing for
    a round trip whose answer could not change the outcome.
    """
    if not _window_rules(record):
        return None, ""
    backend = _backend()
    if backend.name != "x11":
        wid = backend.window_at(x, y)
        if wid is None:
            return None, "no window found under that point"
        # Look up the window info for the allowlist check
        listing = windows(cfg, limit=200)
        if not listing.get("ok"):
            return None, str(listing.get("reason") or "cannot list windows")
        found = None
        for item in listing.get("windows") or []:
            if int(item["id"]) == wid:
                found = item
                break
        if found is None:
            return None, f"window {wid} not in the listing"
        denied = _window_permitted(record, found)
        if denied:
            return None, denied
        return found, ""
    window, why = _window_at(cfg, x, y)
    if why:
        return None, why
    denied = _window_permitted(record, window)
    if denied:
        return None, denied
    return window, ""


def _typing_target(
    cfg: dict[str, Any], record: dict[str, Any]
) -> tuple[dict[str, Any] | None, str]:
    """The window that will receive typing, or why typing must not happen.

    The password guard and the grant's window allowlist answer the same question
    — what is about to receive these characters — so they are decided together,
    before a single key is sent.
    """
    try:
        secure = _backend().secure_input()
    except Exception as exc:  # noqa: BLE001 - a guard that cannot answer must refuse
        return None, f"cannot ask the OS whether a password field has focus ({type(exc).__name__}); refusing to type"
    if secure is True:
        return None, "a password field has focus (the OS reports secure input); refusing to type"
    window, why = _focused_window(cfg)
    if why:
        return None, why
    if window is None:  # pragma: no cover - _focused_window fails with a reason
        return None, "cannot tell which window has input focus; refusing to type blind"
    title = str(window.get("title") or "")
    if not title:
        return None, "the focused window has no readable title; refusing to type blind"
    pattern = _denied_title(cfg)
    if pattern:
        try:
            if re.search(pattern, title, re.IGNORECASE):
                return None, f"the focused window {title!r} looks like an authentication prompt"
        except re.error:
            return None, (
                "desktop.deny_title_pattern is not a valid regular expression; refusing to type"
            )
    denied = _window_permitted(record, window)
    if denied:
        return None, denied
    return window, ""


def screenshot(
    cfg: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None = None,
    region: tuple[int, int, int, int] | None = None,
    now: datetime | None = None,
    grants_override: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Capture the screen to this disk. Nothing here sends it anywhere."""
    record, why = _authorize(cfg, "screenshot", now=now, path=grants_override, input_action=False)
    if record is None:
        return _refuse(cfg, "screenshot", why, now=now)
    moment = now or datetime.now(UTC)
    folder = capture_dir(cfg)
    folder.mkdir(parents=True, exist_ok=True)
    target = Path(path) if path else folder / f"screen-{moment.strftime('%Y%m%dT%H%M%S')}.png"
    _, why = _run(_backend(), _backend().capture, target, region)
    if why:
        return _refuse(cfg, "screenshot", why, now=now)
    try:
        payload = target.read_bytes()
    except OSError as exc:
        return _refuse(cfg, "screenshot", f"capture wrote nothing: {exc}", now=now)
    size = _image_size(target)
    result = _allow(
        cfg,
        "screenshot",
        record,
        now=moment,
        path=grants_override,
        detail={"path": str(target), "bytes": len(payload)},
    )
    result.update(
        {
            "path": str(target),
            "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest()[:16],
            "size": size,
            "note": "the image stays on this disk; Faraday does not upload it",
        }
    )
    return result


def _capture_xlib(target: Path, region: tuple[int, int, int, int] | None) -> None:
    from Xlib import X

    with _display() as display:
        root = display.screen().root
        geometry = root.get_geometry()
        x, y, width, height = (
            region if region else (0, 0, int(geometry.width), int(geometry.height))
        )
        raw = root.get_image(int(x), int(y), int(width), int(height), X.ZPixmap, 0xFFFFFFFF)
        data = raw.data
        try:
            from PIL import Image
        except ImportError as exc:  # pragma: no cover
            raise DesktopUnavailable("Pillow is needed for the Xlib capture fallback") from exc
        image = Image.frombytes("RGB", (int(width), int(height)), data, "raw", "BGRX")
        image.save(target, "PNG")


def _image_size(path: Path) -> list[int] | None:
    try:
        from PIL import Image

        with Image.open(path) as image:
            return [image.width, image.height]
    except Exception:  # noqa: BLE001 - a size we cannot read is None, not a crash
        return None


# --------------------------------------------------------------------------
# Acting
# --------------------------------------------------------------------------
def _keysym(display: Any, name: str) -> int:
    from Xlib import XK

    keysym = XK.string_to_keysym(name)
    if not keysym and len(name) == 1:
        codepoint = ord(name)
        keysym = codepoint if codepoint < 0x100 else XK.string_to_keysym(name)
    return int(keysym or 0)


def _tap(display: Any, keysym: int, *, shift: bool = False) -> bool:
    """Press and release one keysym by keycode, with shift when it needs it."""
    from Xlib import X

    xtest = _xtest(display)
    code = int(display.keysym_to_keycode(keysym) or 0)
    if not code:
        return False
    plain = int(display.keycode_to_keysym(code, 0) or 0)
    shifted = int(display.keycode_to_keysym(code, 1) or 0)
    if keysym == plain and not shift:
        needs_shift = False
    elif keysym == shifted:
        needs_shift = True
    else:
        # The keycode has this keysym at no level we can reach (an AltGr-only
        # symbol on this layout). Pressing it would type a different character;
        # report it as skipped instead.
        return False
    shift_code = int(display.keysym_to_keycode(_keysym(display, "Shift_L")) or 0)
    if needs_shift and shift_code:
        xtest.fake_input(display, X.KeyPress, shift_code)
    xtest.fake_input(display, X.KeyPress, code)
    xtest.fake_input(display, X.KeyRelease, code)
    if needs_shift and shift_code:
        xtest.fake_input(display, X.KeyRelease, shift_code)
    display.sync()
    return True


def type_text(
    cfg: dict[str, Any],
    text: str,
    *,
    now: datetime | None = None,
    grants_override: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Type into whatever has focus. Refuses into an authentication prompt."""
    record, why = _authorize(cfg, "type", now=now, path=grants_override)
    if record is None:
        return _refuse(cfg, "type", why, now=now)
    window, refused = _typing_target(cfg, record)
    if refused:
        return _refuse(cfg, "type", refused, now=now)
    body = str(text)
    ceiling = max(1, int(config_mod.get(cfg, "desktop", "max_type_characters", default=4000)))
    if len(body) > ceiling:
        return _refuse(
            cfg,
            "type",
            f"{len(body)} characters is more than desktop.max_type_characters "
            f"({ceiling}); split it into shorter pieces",
            now=now,
        )
    backend = _backend()
    # Only X11 types by keycode, where Caps Lock changes the case; the others send Unicode.
    caps = _caps_lock_state() if backend.name == "x11" else False
    if caps is None:
        return _refuse(cfg, "type", "cannot read the Caps Lock state; refusing input", now=now)
    if caps:
        return _refuse(
            cfg,
            "type",
            "Caps Lock is on; every letter would arrive in the wrong case — turn it off",
            now=now,
        )
    stop_file = config_mod.data_dir(cfg) / "STOP"
    outcome, why = _run(backend, backend.type_text, body, should_stop=stop_file.exists)
    if why:
        return _refuse(cfg, "type", why, now=now)
    outcome = outcome or {}
    typed = int(outcome.get("typed", len(body)))
    raw_skipped = outcome.get("skipped")
    if isinstance(raw_skipped, int) and not isinstance(raw_skipped, bool):
        skipped_text = ""
        skipped_count = max(0, raw_skipped)
    elif isinstance(raw_skipped, (list, tuple)):
        skipped_text = "".join(str(item) for item in raw_skipped)
        skipped_count = len(skipped_text)
    else:
        skipped_text = str(raw_skipped or "")
        skipped_count = len(skipped_text)
    stopped = bool(outcome.get("stopped"))
    if stopped:
        moment = now or datetime.now(UTC)
        reason = f"the STOP file appeared after {typed} character(s); the rest was not sent"
        _journal(
            cfg,
            {"at": moment.isoformat(), "event": "desktop_refused", "action": "type", "reason": reason},
        )
        return {"ok": False, "action": "type", "reason": reason, "typed": typed}
    if typed == 0:
        return _refuse(cfg, "type", "no character could be mapped to a keycode", now=now)
    moment = now or datetime.now(UTC)
    result = _allow(
        cfg,
        "type",
        record,
        now=moment,
        path=grants_override,
        detail={
            "characters": typed,
            "skipped": skipped_text[:40],
            "window": (window or {}).get("id"),
        },
    )
    result.update({"typed": typed, "skipped": skipped_text})
    if skipped_count:
        result["reason"] = f"skipped {skipped_count} character(s) this keyboard cannot type"
    return result


def key(
    cfg: dict[str, Any],
    combo: str,
    *,
    now: datetime | None = None,
    grants_override: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Press a chord: `ctrl+l`, `alt+Tab`, `Return`, `ctrl+shift+t`."""
    record, why = _authorize(cfg, "key", now=now, path=grants_override)
    if record is None:
        return _refuse(cfg, "key", why, now=now)
    window, refused = _typing_target(cfg, record)
    if refused:
        return _refuse(cfg, "key", refused, now=now)
    backend = _backend()
    try:
        desktop_backend.normalize_combo(combo, sys.platform)
    except ValueError as exc:
        return _refuse(cfg, "key", str(exc), now=now)
    _, why = _run(backend, backend.key, str(combo))
    if why:
        return _refuse(cfg, "key", why, now=now)
    moment = now or datetime.now(UTC)
    result = _allow(
        cfg,
        "key",
        record,
        now=moment,
        path=grants_override,
        detail={"combo": str(combo), "window": (window or {}).get("id")},
    )
    result["combo"] = str(combo)
    return result


def move(
    cfg: dict[str, Any],
    x: int,
    y: int,
    *,
    now: datetime | None = None,
    grants_override: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    record, why = _authorize(cfg, "move", now=now, path=grants_override)
    if record is None:
        return _refuse(cfg, "move", why, now=now)
    window, why = _pointer_target(cfg, record, int(x), int(y))
    if why:
        return _refuse(cfg, "move", why, now=now)
    backend = _backend()
    _, why = _run(backend, backend.move, int(x), int(y))
    if why:
        return _refuse(cfg, "move", why, now=now)
    moment = now or datetime.now(UTC)
    result = _allow(
        cfg,
        "move",
        record,
        now=moment,
        path=grants_override,
        detail={"x": int(x), "y": int(y), "window": (window or {}).get("id")},
    )
    result.update({"x": int(x), "y": int(y)})
    return result


def click(
    cfg: dict[str, Any],
    x: int,
    y: int,
    *,
    button: int = 1,
    count: int = 1,
    now: datetime | None = None,
    grants_override: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Move, then click. `button` 1 left, 2 middle, 3 right."""
    record, why = _authorize(cfg, "click", now=now, path=grants_override)
    if record is None:
        return _refuse(cfg, "click", why, now=now)
    if int(button) not in (1, 2, 3):
        return _refuse(cfg, "click", f"button {button} is not 1, 2 or 3", now=now)
    window, why = _pointer_target(cfg, record, int(x), int(y))
    if why:
        return _refuse(cfg, "click", why, now=now)
    presses = max(1, min(int(count), 3))
    backend = _backend()
    name = {1: "left", 2: "middle", 3: "right"}[int(button)]
    _, why = _run(backend, backend.click, int(x), int(y), name, presses)
    if why:
        return _refuse(cfg, "click", why, now=now)
    moment = now or datetime.now(UTC)
    result = _allow(
        cfg,
        "click",
        record,
        now=moment,
        path=grants_override,
        detail={
            "x": int(x),
            "y": int(y),
            "button": int(button),
            "count": presses,
            "window": (window or {}).get("id"),
        },
    )
    result.update({"x": int(x), "y": int(y), "button": int(button), "count": presses})
    return result


def scroll(
    cfg: dict[str, Any],
    x: int,
    y: int,
    *,
    clicks: int = 3,
    now: datetime | None = None,
    grants_override: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Wheel clicks: positive is up (button 4), negative is down (button 5)."""
    record, why = _authorize(cfg, "scroll", now=now, path=grants_override)
    if record is None:
        return _refuse(cfg, "scroll", why, now=now)
    amount = int(clicks)
    if amount == 0:
        return _refuse(cfg, "scroll", "clicks cannot be zero", now=now)
    window, why = _pointer_target(cfg, record, int(x), int(y))
    if why:
        return _refuse(cfg, "scroll", why, now=now)
    sent = min(abs(amount), 30)
    delivered = sent if amount > 0 else -sent
    backend = _backend()
    _, why = _run(backend, backend.scroll, int(x), int(y), 0, delivered)
    if why:
        return _refuse(cfg, "scroll", why, now=now)
    moment = now or datetime.now(UTC)
    result = _allow(
        cfg,
        "scroll",
        record,
        now=moment,
        path=grants_override,
        detail={
            "x": int(x),
            "y": int(y),
            "clicks": delivered,
            "requested": amount,
            "window": (window or {}).get("id"),
        },
    )
    result.update({"x": int(x), "y": int(y), "clicks": delivered})
    if delivered != amount:
        result["capped"] = True
        result["requested"] = amount
    return result


def drag(
    cfg: dict[str, Any],
    start: tuple[int, int],
    end: tuple[int, int],
    *,
    button: int = 1,
    steps: int = 12,
    now: datetime | None = None,
    grants_override: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Press, move in steps, release — selecting or moving a window."""
    record, why = _authorize(cfg, "drag", now=now, path=grants_override)
    if record is None:
        return _refuse(cfg, "drag", why, now=now)
    x1, y1 = int(start[0]), int(start[1])
    x2, y2 = int(end[0]), int(end[1])
    # Both ends are checked: a drag that starts inside the allowed window and
    # ends outside it drops or moves something the grant was never about.
    window, why = _pointer_target(cfg, record, x1, y1)
    if why:
        return _refuse(cfg, "drag", why, now=now)
    end_window, why = _pointer_target(cfg, record, x2, y2)
    if why:
        return _refuse(cfg, "drag", why, now=now)
    count = max(2, min(int(steps), 40))
    backend = _backend()
    name = {1: "left", 2: "middle", 3: "right"}.get(int(button), "left")
    _, why = _run(backend, backend.drag, x1, y1, x2, y2, name, steps=count)
    if why:
        return _refuse(cfg, "drag", why, now=now)
    moment = now or datetime.now(UTC)
    result = _allow(
        cfg,
        "drag",
        record,
        now=moment,
        path=grants_override,
        detail={
            "from": [x1, y1],
            "to": [x2, y2],
            "window": (window or {}).get("id"),
            "end_window": (end_window or {}).get("id"),
        },
    )
    result.update({"from": [x1, y1], "to": [x2, y2]})
    return result


def focus(
    cfg: dict[str, Any],
    window_id: int | None = None,
    *,
    now: datetime | None = None,
    grants_override: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Raise and focus a window, by id or by title substring."""
    record, why = _authorize(cfg, "focus_window", now=now, path=grants_override)
    if record is None:
        return _refuse(cfg, "focus_window", why, now=now)
    target: dict[str, Any] | None = None
    if window_id:
        listing = windows(cfg, limit=200)
        target = next(
            (item for item in listing.get("windows") or [] if int(item["id"]) == int(window_id)),
            None,
        )
        chosen = int(window_id)
    else:
        target = focused_window(cfg)
        chosen = int(target["id"]) if target else 0
    if target is None and window_id:
        return _refuse(cfg, "focus_window", f"no mapped window {window_id}", now=now)
    if not chosen:
        return _refuse(cfg, "focus_window", "there is no focused window to raise", now=now)
    backend = _backend()
    _, why = _run(backend, backend.focus, chosen)
    if why:
        return _refuse(cfg, "focus_window", why, now=now)
    moment = now or datetime.now(UTC)
    result = _allow(
        cfg, "focus_window", record, now=moment, path=grants_override, detail={"window": chosen}
    )
    result.update({"window": chosen, "title": (target or {}).get("title", "")})
    return result


# --------------------------------------------------------------------------
# The operator surface
# --------------------------------------------------------------------------
def status(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    moment = now or datetime.now(UTC)
    record = active_grant(cfg, now=moment, path=path)
    remaining = 0.0
    if record:
        expires = _stamp(record.get("expires_at"))
        remaining = max(0.0, (expires - moment).total_seconds()) if expires else 0.0
    history = load_grants(cfg, path=path)["grants"]
    return {
        "ok": True,
        "at": moment.isoformat(),
        "enabled": enabled(cfg),
        "capabilities": capabilities(cfg),
        "grant": (
            {
                "id": record.get("id"),
                "reason": record.get("reason"),
                "actor": record.get("actor"),
                "issued_at": record.get("issued_at"),
                "expires_at": record.get("expires_at"),
                "remaining_s": round(remaining),
                "actions": int(record.get("actions") or 0),
                "scopes": list(record.get("scopes") or []),
                "windows": list(record.get("windows") or []),
            }
            if record
            else None
        ),
        "recent_grants": [
            {
                "id": item.get("id"),
                "reason": item.get("reason"),
                "expires_at": item.get("expires_at"),
                "revoked_at": item.get("revoked_at"),
                "actions": int(item.get("actions") or 0),
                "scopes": list(item.get("scopes") or []),
                "windows": list(item.get("windows") or []),
            }
            for item in history[-5:]
        ],
        "rate_limit_per_minute": _rate(cfg),
    }

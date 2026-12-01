"""Small, isolated AT-SPI queries for the workbench screen controls."""
from __future__ import annotations

import json
import re
import subprocess
import unicodedata
from dataclasses import dataclass

_MAX_OUTPUT = 262144
_SCRIPT = r"""
import json, re, subprocess, sys

def out(value):
    print(json.dumps(value, ensure_ascii=True, separators=(",", ":")))
    raise SystemExit(0)

def ask(*argv):
    done = subprocess.run(argv, capture_output=True, text=True, timeout=0.6, check=False)
    return done.stdout if done.returncode == 0 else ""

mode, window, px, py = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
many = mode == "controls"
nothing = [] if many else None
try:
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
except Exception:
    out(nothing)
pid = re.search(r"_NET_WM_PID\(CARDINAL\)\s*=\s*(\d+)", ask("xprop", "-id", str(window), "_NET_WM_PID"))
text = ask("xwininfo", "-id", str(window))
area = [re.search(pattern + r"\s*(-?\d+)", text) for pattern in
        ("Absolute upper-left X:", "Absolute upper-left Y:", "Width:", "Height:")]
if window <= 0 or pid is None or None in area:
    out(nothing)
pid = int(pid.group(1))
left, top, width, height = (int(found.group(1)) for found in area)
R, S = Atspi.Role, Atspi.StateType
# Things a person presses or types into. Panels and labels would fill the list before any of them.
ACTS = {R.PUSH_BUTTON, R.TOGGLE_BUTTON, R.CHECK_BOX, R.RADIO_BUTTON, R.LINK, R.ENTRY, R.PASSWORD_TEXT, R.TEXT,
        R.COMBO_BOX, R.MENU_ITEM, R.CHECK_MENU_ITEM, R.RADIO_MENU_ITEM, R.MENU, R.PAGE_TAB, R.SPIN_BUTTON,
        R.SLIDER, R.LIST_ITEM, R.TREE_ITEM, R.EDITBAR}
TYPED = {R.ENTRY, R.TEXT, R.EDITBAR}

def describe(node, role, states):
    rect = node.get_extents(Atspi.CoordType.SCREEN)
    box = [int(rect.x), int(rect.y), int(rect.width), int(rect.height)]
    if (box[2] <= 0 or box[3] <= 0 or box[0] < left or box[1] < top
            or box[0] + box[2] > left + width or box[1] + box[3] > top + height):
        return None
    secret = role == R.PASSWORD_TEXT
    return {"role": str(node.get_role_name() or "")[:80], "name": str(node.get_name() or "")[:512],
            "editable": role in TYPED and not secret and states.contains(S.EDITABLE),
            "password": secret, "bounds": box}

found, seen = [], 0
desktop = Atspi.get_desktop(0)
pending = []
for index in range(min(desktop.get_child_count(), 200)):
    try:
        app = desktop.get_child_at_index(index)
        if app is not None and app.get_process_id() == pid:
            pending.append(app)
    except Exception:
        continue
while pending and seen < 6000:
    node = pending.pop()
    seen += 1
    try:
        role, states = node.get_role(), node.get_state_set()
        showing = states.contains(S.SHOWING) and states.contains(S.VISIBLE)
        item = None
        if showing and role in ACTS and (many or mode == "identify" or states.contains(S.FOCUSED)):
            item = describe(node, role, states)
        if item is not None:
            x, y, w, h = item["bounds"]
            if many:
                found.append(item)
                if len(found) >= 200:
                    break
            elif mode == "focused" or (x <= px < x + w and y <= py < y + h):
                found.append(item)
        # A hidden part of a window has nothing in it to press. The application itself is never "showing".
        if showing or role in (R.APPLICATION, R.FRAME, R.WINDOW, R.DIALOG):
            for index in reversed(range(min(int(node.get_child_count()), 400))):
                child = node.get_child_at_index(index)
                if child is not None:
                    pending.append(child)
    except Exception:
        continue
if many:
    out(found)
# The smallest one there is the one on top of what contains it.
out(min(found, key=lambda item: item["bounds"][2] * item["bounds"][3]) if found else None)
"""
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_BIDI = {
    "\u061c",
    "\u200e",
    "\u200f",
    "\u202a",
    "\u202b",
    "\u202c",
    "\u202d",
    "\u202e",
    "\u2066",
    "\u2067",
    "\u2068",
    "\u2069",
}


@dataclass(frozen=True)
class Element:
    role: str
    name: str
    editable: bool
    password: bool
    bounds: tuple[int, int, int, int] | None


def _clean(value: object, limit: int = 512) -> str:
    text = "".join(
        char
        for char in str(value or "")
        if char not in _BIDI
        and not _CONTROL.match(char)
        and unicodedata.category(char) not in {"Cf", "Cs"}
    )
    return text[:limit]


def _query(mode: str, window_id: int, x: int = 0, y: int = 0) -> Element | None:
    try:
        result = subprocess.run(
            [
                "python3",
                "-I",
                "-c",
                _SCRIPT,
                mode,
                str(int(window_id)),
                str(int(x)),
                str(int(y)),
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        output = result.stdout
        if not isinstance(output, str) or result.returncode != 0:
            return None
        if len(output.encode("utf-8")) > _MAX_OUTPUT:
            return None
        value = json.loads(output)
        if not isinstance(value, dict):
            return None
        role = _clean(value.get("role"), 80)
        name = _clean(value.get("name"))
        raw_bounds = value.get("bounds")
        bounds = None
        if (
            isinstance(raw_bounds, list)
            and len(raw_bounds) == 4
            and all(isinstance(part, int) for part in raw_bounds)
            and raw_bounds[2] >= 0
            and raw_bounds[3] >= 0
        ):
            bounds = tuple(raw_bounds)
        password = value.get("password") is True or "password" in role.casefold()
        text_role = role.casefold() in {"text", "text entry", "entry", "editable text"}
        return Element(
            role=role,
            name=name,
            editable=value.get("editable") is True and text_role and not password,
            password=password,
            bounds=bounds,
        )
    except Exception:  # noqa: BLE001 - accessibility failures must fail closed
        return None


def controls(window_id: int) -> list[Element]:
    """Return at most 200 visible accessible controls, or an empty list."""
    try:
        result = subprocess.run(
            [
                "python3",
                "-I",
                "-c",
                _SCRIPT,
                "controls",
                str(int(window_id)),
                "0",
                "0",
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        output = result.stdout
        if (
            not isinstance(output, str)
            or result.returncode != 0
            or len(output.encode("utf-8")) > _MAX_OUTPUT
        ):
            return []
        value = json.loads(output)
        if not isinstance(value, list):
            return []
        elements: list[Element] = []
        for item in value[:200]:
            if not isinstance(item, dict):
                continue
            role = _clean(item.get("role"), 80)
            name = _clean(item.get("name"))
            raw_bounds = item.get("bounds")
            bounds = None
            if (
                isinstance(raw_bounds, list)
                and len(raw_bounds) == 4
                and all(isinstance(part, int) for part in raw_bounds)
                and raw_bounds[2] > 0
                and raw_bounds[3] > 0
            ):
                bounds = tuple(raw_bounds)
            if bounds is None:
                continue
            password = item.get("password") is True or "password" in role.casefold()
            text_role = role.casefold() in {"text", "text entry", "entry", "editable text"}
            elements.append(
                Element(
                    role=role,
                    name=name,
                    editable=item.get("editable") is True and text_role and not password,
                    password=password,
                    bounds=bounds,
                )
            )
        return elements
    except Exception:  # noqa: BLE001 - accessibility failures must fail closed
        return []


def identify(window_id: int, x: int, y: int) -> Element | None:
    """Identify the accessible element at a screen coordinate, or fail closed."""
    return _query("identify", window_id, x, y)


def focused(window_id: int) -> Element | None:
    """Return the focused accessible element within a window, or fail closed."""
    return _query("focused", window_id)

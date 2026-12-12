"""The App's own settings, kept in the Faraday home so they survive a restart.

The App keeps its look and layout choices (theme, sidebar, mascot, the model
picked per project, the Live face) in the browser's ``localStorage``. The
browser keys that storage by origin, and an origin includes the port. The host
binds a new ephemeral port on every launch, so every launch opened an empty
storage and every choice fell back to its default.

This module keeps a copy of those keys in ``state/app-ui-state.json``. The host
hands the copy to the page before the App's scripts run (``ui-state-snapshot.js``) and
takes changes back (``PUT /faraday/ui-state``). Only keys the App owns are
kept: names that start with ``faraday.`` or ``faraday-``.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

from .. import paths
from ..fsutil import atomic_write_text, read_json

FILE_NAME = "app-ui-state.json"
SCHEMA_VERSION = 1
KEY_RE = re.compile(r"^faraday[.\-][A-Za-z0-9._\-]{1,120}$")
MAX_KEYS = 100
MAX_VALUE_CHARS = 64 * 1024
MAX_TOTAL_CHARS = 256 * 1024
MAX_BODY = 512 * 1024

_LOCK = threading.Lock()


class UiStateError(ValueError):
    """A change the store refuses. The message is safe to show the owner."""


def default_path() -> Path:
    return paths.state_file(FILE_NAME)


def _valid_items(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {
        key: value
        for key, value in raw.items()
        if isinstance(key, str)
        and KEY_RE.match(key)
        and isinstance(value, str)
        and len(value) <= MAX_VALUE_CHARS
    }


def load(path: str | Path | None = None) -> dict[str, Any]:
    """Return ``{"saved": bool, "items": {key: value}}``.

    ``saved`` is false until the App has written once, so the page knows to
    send up what an older version of the App left in the browser.
    """
    target = Path(path) if path else default_path()
    if not target.is_file():
        return {"saved": False, "items": {}}
    data = read_json(target, None)
    if not isinstance(data, dict):
        # An unreadable file keeps nothing, so let the page send up what the
        # browser still holds rather than clearing it.
        return {"saved": False, "items": {}}
    return {"saved": True, "items": _valid_items(data.get("items"))}


def _check_changes(changes: Any) -> dict[str, str | None]:
    if not isinstance(changes, dict):
        raise UiStateError("changes must be an object of setting names to text or null")
    checked: dict[str, str | None] = {}
    for key, value in changes.items():
        if not isinstance(key, str) or not KEY_RE.match(key):
            raise UiStateError(f"{str(key)[:60]!r} is not an App setting name")
        if value is not None and not isinstance(value, str):
            raise UiStateError(f"{key} must be text or null")
        if isinstance(value, str) and len(value) > MAX_VALUE_CHARS:
            raise UiStateError(f"{key} is longer than {MAX_VALUE_CHARS} characters")
        checked[key] = value
    return checked


def apply_changes(changes: Any, path: str | Path | None = None) -> dict[str, Any]:
    """Merge ``{key: text}`` (set) and ``{key: None}`` (remove) into the file."""
    checked = _check_changes(changes)
    target = Path(path) if path else default_path()
    with _LOCK:
        items = dict(load(target)["items"])
        for key, value in checked.items():
            if value is None:
                items.pop(key, None)
            else:
                items[key] = value
        if len(items) > MAX_KEYS:
            raise UiStateError(f"the App may keep at most {MAX_KEYS} settings")
        if sum(len(k) + len(v) for k, v in items.items()) > MAX_TOTAL_CHARS:
            raise UiStateError("the App's settings are too large to keep")
        payload = {"schema_version": SCHEMA_VERSION, "items": dict(sorted(items.items()))}
        atomic_write_text(target, json.dumps(payload, indent=2) + "\n")
    return {"saved": True, "items": items}


def snapshot_script(path: str | Path | None = None) -> bytes:
    """The classic script the App pages load before their modules."""
    state = load(path)
    # Escape what could end the script element or start markup inside it.
    text = (
        json.dumps(state, ensure_ascii=True, sort_keys=True)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    return f"globalThis.__FARADAY_UI_STATE__ = {text};\n".encode("utf-8")

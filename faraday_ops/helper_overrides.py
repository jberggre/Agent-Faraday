"""Fixes the owner confirmed for a helper, kept beside the config instead of editing it.

A helper blocked in config because its model was not listed can be lifted, or pointed at a model the
account now lists, from Dashboard -> System. The change lives in `state/helper_overrides.json` under the
harness home, so `config/config.yaml` stays as written and the fix can be put back.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
from datetime import UTC, datetime
from typing import Any

from . import paths

FILE = "helper_overrides.json"


def load() -> dict[str, dict[str, Any]]:
    try:
        # Read-only: looking for a fix must not create the harness home.
        data = json.loads((paths.home() / "state" / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _save(data: dict[str, dict[str, Any]]) -> None:
    target = paths.state_file(FILE)
    fd, tmp = tempfile.mkstemp(prefix=".helper_overrides.", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
        os.replace(tmp, target)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def set_override(name: str, *, model: str = "", reason: str = "") -> None:
    data = load()
    data[name] = {
        "unblocked": True,
        "model": model,
        "reason": reason,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    _save(data)


def clear(name: str) -> bool:
    data = load()
    if name not in data:
        return False
    del data[name]
    _save(data)
    return True


def apply(name: str, command: tuple[str, ...], blocked_reason: str) -> tuple[tuple[str, ...], str]:
    """The command and block a helper really has, after any confirmed fix."""
    entry = load().get(name)
    if not entry or entry.get("unblocked") is not True:
        return command, blocked_reason
    model = entry.get("model") if isinstance(entry.get("model"), str) else ""
    if model and "--model" in command:
        index = command.index("--model")
        if index + 1 < len(command):
            command = (*command[: index + 1], model, *command[index + 2 :])
    return command, ""

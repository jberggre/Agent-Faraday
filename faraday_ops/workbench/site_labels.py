"""Display names for Websites & Apps. A label is only a name on the card: the folder is never renamed."""
from __future__ import annotations

import contextlib
import json
import os
import tempfile

from .. import paths
from .errors import WorkbenchError

FILE = "site_labels.json"
MAX_LABEL = 80


def load() -> dict[str, str]:
    try:
        data = json.loads((paths.home() / "state" / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}


def clean(raw: object) -> str:
    text = raw if isinstance(raw, str) else ""
    text = text.strip()
    if len(text) > MAX_LABEL or any(not ch.isprintable() for ch in text):
        raise WorkbenchError(400, "invalid_name", f"a name is at most {MAX_LABEL} plain characters")
    return text


def save(path: str, label: str) -> None:
    data = load()
    if label:
        data[path] = label
    else:
        data.pop(path, None)
    target = paths.state_file(FILE)
    fd, tmp = tempfile.mkstemp(prefix=".site_labels.", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
        os.replace(tmp, target)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise

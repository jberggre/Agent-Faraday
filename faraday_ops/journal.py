"""The autonomy journal's one rule: a line says what produced it.

`autonomy.jsonl` is the append-only truth for autonomous work, so a
reader has to be able to answer "what failed?" from the file alone. A line that
records ``ok: false`` and nothing else cannot be answered: the audit surface
collapsed it into a bucket called ``error``, which named no handler and gave
nobody anything to fix.

Every writer appends through :func:`write`/:func:`append`, which stamps
``action`` from the record's explicit action, its ``kind``, its ``event`` or its
``outcome``. A record with none of those is still written, but labelled
``unattributed`` — losing the evidence would be worse than admitting it is
unlabelled.

**A refusal is not a fault.** The rails (desk presence, the GPU lease, a pause,
quiet hours, a job that names no goal) refuse work all the time and record
``ok: false``, because the journal is the truth rather than a success-only log.
:func:`is_refusal` marks those, so an audit counts real failures instead of the
gate doing its job.

**Lines written before this rule existed** carry no attribution at all. They are
reported as ``unattributed (pre-fix)`` with that disposition, never folded into
the fault count (see :data:`PRE_FIX_DISPOSITION`).
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any

from . import config as config_mod

#: Size at which a journal rotates to ``<name>.1``.
JOURNAL_MAX_BYTES = 8_000_000
#: How much of a journal a per-turn reader looks at.
TAIL_BYTES = 2_000_000

#: Fallback action for a record that names nothing that produced it.
UNATTRIBUTED = "unattributed"
#: The attribution marker given to lines recorded before the rule existed.
PRE_FIX = "unattributed (pre-fix)"
PRE_FIX_MARK = "pre-fix back-fill"
PRE_FIX_DISPOSITION = (
    "pre-fix line: recorded before every writer stamped an action. Its action is "
    "recovered from the line's own kind/outcome where one exists; it is reported "
    "in its own class, not counted as a current fault"
)
#: How many unattributed lines an audit report quotes.
MAX_UNATTRIBUTED_IN_REPORT = 10

#: Fields a record may already use to name what happened.
ATTRIBUTION_FIELDS = ("action", "kind", "event", "outcome")

#: Deliberate refusals: the guard said no, nothing is broken.
REFUSAL_ACTIONS = frozenset({"skipped", "refused", "blocked", "declined"})
#: Reasons the guards write. Kept as prefixes so the measured value stays visible.
REFUSAL_REASONS = (
    "desk busy",
    "not eligible",
    "names no goal",
    "no goal",
    "sprints_enabled is false",
    "planning_enabled and daemons.sprints_enabled are false",
    "quiet hours",
    "paused",
    "thermal",
    "gpu at",
    "kill switch",
    "budget",
)


def path_for(cfg: dict[str, Any]) -> Path:
    return config_mod.data_dir(cfg) / "autonomy.jsonl"


def action_of(record: dict[str, Any]) -> str:
    """What produced the line: its action, else its kind, event or outcome."""
    for field in ATTRIBUTION_FIELDS:
        value = str(record.get(field) or "").strip()
        if value:
            return value
    return ""


def attributed(record: dict[str, Any], *, default_action: str = "") -> dict[str, Any]:
    """A copy of ``record`` that names what produced it."""
    out = dict(record)
    out["action"] = str(
        out.get("action") or action_of(out) or default_action or UNATTRIBUTED
    )
    if out.get("ok") is False and is_refusal(out):
        out.setdefault("refused", True)
    return out


def is_refusal(record: dict[str, Any]) -> bool:
    """Whether a line records the guard refusing work rather than a fault."""
    if record.get("refused") is True:
        return True
    action = str(record.get("action") or "").strip().lower()
    if action in REFUSAL_ACTIONS:
        return True
    reason = str(record.get("reason") or "").strip().lower()
    return any(reason.startswith(prefix) for prefix in REFUSAL_REASONS)


def is_pre_fix(record: dict[str, Any]) -> bool:
    """A line already marked as recorded before attribution existed."""
    marker = str(record.get("attribution") or "").strip().lower()
    return marker.startswith(PRE_FIX_MARK) or str(record.get("action") or "").strip() in (
        UNATTRIBUTED,
        PRE_FIX,
    )


def is_anonymous(record: dict[str, Any]) -> bool:
    """A failure line that names nothing that produced it (the old defect)."""
    return record.get("ok") is False and not action_of(record)


def append_line(target: Path, line: str, *, max_bytes: int | None = None) -> Path:
    """Append one line to a private JSONL journal, rotating it at a size cap.

    The file is created 0600 (and an existing looser one is tightened): the
    journals hold prompts' shapes, reasons and compaction summaries. Past the
    cap the current file becomes ``<name>.1``, replacing the previous one, so a
    journal costs at most twice the cap on disk.
    """
    target = Path(target)
    cap = JOURNAL_MAX_BYTES if max_bytes is None else max_bytes
    target.parent.mkdir(parents=True, exist_ok=True)
    data = line.encode("utf-8")
    with contextlib.suppress(OSError):
        if target.stat().st_size and target.stat().st_size + len(data) > cap:
            os.replace(target, target.with_name(target.name + ".1"))
    fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        with contextlib.suppress(OSError):
            os.fchmod(fd, 0o600)
        os.write(fd, data)
    finally:
        os.close(fd)
    return target


def tail_lines(path: Path, *, max_bytes: int | None = None) -> list[str]:
    """The last whole lines of a journal, reading at most ``max_bytes``.

    A reader on every mission turn must not load a year of history; it sees the
    newest ``TAIL_BYTES`` and drops the line the cut tore in half.
    """
    limit = TAIL_BYTES if max_bytes is None else max_bytes
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            start = max(0, size - limit)
            handle.seek(start)
            chunk = handle.read()
    except OSError:
        return []
    lines = chunk.decode("utf-8", errors="replace").splitlines()
    if start > 0 and lines:
        lines = lines[1:]
    return lines


def write(target: Path, record: dict[str, Any]) -> Path:
    """Append one attributed line to ``target``."""
    return append_line(
        Path(target), json.dumps(attributed(record), sort_keys=True, default=str) + "\n"
    )


def append(
    cfg: dict[str, Any], record: dict[str, Any], *, path: str | Path | None = None
) -> Path:
    """Append one attributed line to the configured journal, or to ``path``."""
    return write(Path(path) if path else path_for(cfg), record)

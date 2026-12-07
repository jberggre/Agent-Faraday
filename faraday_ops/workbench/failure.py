"""Plain words for a run that did not finish.

A run can end in failure with nothing for the person to read (the model returned an empty reply, the
step budget ran out, a loop guard stopped it). The conversation then shows silence and the person has to
ask what happened. These helpers turn the reason and what the run did into a short account that is saved
into the conversation, so a failure always explains itself.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_TOOL_TIMEOUT_ERROR = re.compile(r"\b(?:command|git)\s+exceeded\s+\d+(?:\.\d+)?s\b", re.IGNORECASE)
READ_TOOLS = frozenset({"fs_read", "fs_list", "fs_glob", "memory_read"})
SEARCH_TOOLS = frozenset({"fs_search"})
WRITE_TOOLS = frozenset(
    {
        "fs_write",
        "fs_patch",
        "fs_multi_edit",
        "site_create",
        "put_for_review",
    }
)
COMMIT_TOOLS = frozenset({"git_commit"})
RUN_TOOLS = frozenset({"shell_run", "proc_start", "test_run"})
SHOWN = 6  # file names listed before "and N more"
EXCERPT_CHARS = 600


def _clean(text: object, limit: int) -> str:
    value = _CONTROL.sub("", str(text or ""))
    value = " ".join(value.split())
    return value[:limit]


def friendly_reason(reason: str) -> str:
    # Room for several models, each with the service's own (already shortened) words,
    # so the last model tried is never the one cut off.
    raw = _clean(reason, 800)
    if not raw:
        return "It stopped without a reason being recorded."
    low = raw.lower()
    if low.startswith("model returned no text or tool call"):
        return "The model stopped without giving an answer."
    steps = re.search(r"step budget spent \((\d+)\)", low)
    if steps:
        return f"It used all {steps.group(1)} steps before finishing."
    if low.startswith(("runtime budget spent", "timed out after")):
        return "It ran out of time before finishing."
    if low.startswith("tool_loop"):
        return "It got stuck repeating the same action."
    if low.startswith("policy_refused"):
        return "A safety rule refused what it tried."
    text = raw[0].upper() + raw[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


def _shown(items: list[str]) -> str:
    unique = list(dict.fromkeys(items))
    head = ", ".join(unique[:SHOWN])
    return head + (f" and {len(unique) - SHOWN} more" if len(unique) > SHOWN else "")


def _is_write_tool(name: str) -> bool:
    """True when *name* is a write tool, whether core or plugin."""
    if name in WRITE_TOOLS:
        return True
    from .. import plugin_api
    entry = plugin_api.active().tools.get(name)
    return entry is not None and entry.kind == "write"


def account(reason: str, activity: Sequence[tuple[str, str, bool]], last_text: str) -> str:
    """What happened, what was done, and the last thing the model said, in a few plain lines."""
    lines = [f"I did not finish. {friendly_reason(reason)}", ""]
    if not activity:
        lines.append("I did not get as far as using any tool.")
    else:
        lines.append("What I did before stopping:")
        looked = [_clean(t, 80) for n, t, _ in activity if n in READ_TOOLS and t]
        searched = sum(1 for n, _t, _ok in activity if n in SEARCH_TOOLS)
        ran = [ok for n, _t, ok in activity if n in RUN_TOOLS]
        wrote = [_clean(t, 80) for n, t, ok in activity if _is_write_tool(n) and t and ok]
        if looked:
            lines.append(f"- looked at {_shown(looked)}")
        if searched:
            lines.append(f"- searched the project {searched} time{'s' if searched != 1 else ''}")
        if ran:
            failed = sum(1 for ok in ran if not ok)
            lines.append(f"- ran {len(ran)} command{'s' if len(ran) != 1 else ''}" + (f" ({failed} failed)" if failed else ""))
        committed = [_clean(t, 80) for n, t, ok in activity if n in COMMIT_TOOLS and t and ok]
        if wrote:
            lines.append(f"- wrote {_shown(wrote)}")
        elif ran:
            lines.append("- wrote nothing itself; a command it ran may have")
        elif any(n == "delegate" for n, _t, _ok in activity):
            lines.append("- wrote nothing itself; an agent it called may have")
        else:
            lines.append("- wrote nothing")
        if committed:
            lines.append(f"- committed {_shown(committed)}")
    said = _clean(last_text, EXCERPT_CHARS)
    if said:
        lines += ["", f'The last thing I said was: "{said}"']
    lines += ["", "Ask me to continue, or narrow the question and I will try again."]
    raw = _clean(reason, 200)
    if raw:
        lines.append(f"(Technical reason: {raw})")  # kept for scripts and for anyone debugging
    return "\n".join(lines)


def ensure_text(text: str, reason: str, activity: Sequence[tuple[str, str, bool]], last_text: str) -> str:
    """`text` if there is any, otherwise the account."""
    return text if str(text or "").strip() else account(reason, activity, last_text)


def _has_command_timeout_event(events: Sequence[dict[str, Any]]) -> bool:
    """Return True when a run.tool event failed because a shell/test/git command hit its timeout."""
    for event in events:
        if not isinstance(event, dict) or event.get("kind") != "run.tool":
            continue
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        result = data.get("result")
        if not isinstance(result, dict) or result.get("ok"):
            continue
        err = str(result.get("error") or "")
        if _TOOL_TIMEOUT_ERROR.search(err):
            return True
        if data.get("tool") in RUN_TOOLS and "timed out" in err.lower():
            return True
    return False


def classify_run_failure(reason: str, events: Sequence[dict[str, Any]] = ()) -> str:
    """Classify a failed or cancelled run from *reason* and recorded *events*."""
    if _has_command_timeout_event(events):
        return "command_timeout"
    low = _clean(reason, 800).lower()
    if not low:
        return "other"
    if low.startswith("step budget spent"):
        return "step_budget"
    if low.startswith(("runtime budget spent", "timed out after")):
        return "runtime_timeout"
    if low.startswith("tool_loop"):
        return "tool_loop"
    if low.startswith(("policy_refused", "approval_denied")):
        return "policy_refused"
    if low.startswith("model returned no text"):
        return "empty_model"
    if low.startswith("model_error:") or "gpu minutes" in low:
        return "model_error"
    if "failed the same way" in low or "still fails after" in low:
        return "check_failed"
    return "other"


def count_failure_classes(db_path: Path | str) -> dict[str, int]:
    """Count failed and cancelled runs in *db_path* by failure class."""
    path = Path(db_path)
    if not path.is_file() or path.stat().st_size == 0:
        return {}
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, reason FROM runs WHERE status IN ('failed', 'cancelled')"
        ).fetchall()
        if not rows:
            return {}
        tool_events: dict[str, list[dict[str, Any]]] = {}
        for ev in conn.execute(
            "SELECT run_id, data FROM run_events WHERE kind = 'run.tool'"
        ):
            try:
                data = json.loads(ev["data"])
            except (TypeError, ValueError):
                data = {}
            tool_events.setdefault(ev["run_id"], []).append(
                {"kind": "run.tool", "data": data}
            )
        counts: Counter[str] = Counter()
        for row in rows:
            cls = classify_run_failure(str(row["reason"] or ""), tool_events.get(row["id"], ()))
            counts[cls] += 1
        return dict(counts.most_common())
    finally:
        conn.close()

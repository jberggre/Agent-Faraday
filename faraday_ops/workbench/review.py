"""What one run did, from the events already kept: no model is asked and nothing is sent anywhere.

A timeline in plain words, what changed, what was asked and answered, what went wrong, and, where a rule fits,
what to say next time. It reports what was recorded; it does not judge whether the work is right.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import failure

MAX_TIMELINE = 200
REPEAT = 3  # the same action this often is worth a word
REWRITE = 4
_CALLS = {"run.tool"}
_DECIDED = {"approved": "allowed", "denied": "refused", "expired": "not answered in time",
            "cancelled": "not answered before the run stopped", "pending": "still waiting", "answered": "answered"}


def _clean(text: object, limit: int = 120) -> str:
    value = failure._clean(text, limit + 1)
    return value if len(value) <= limit else value[:limit] + "…"


def _when(value: object) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def _words(tool: str, target: str) -> str:
    target = _clean(target, 80)
    if tool in ("fs_list", "fs_glob"):
        return "Looked at the files"
    if tool in failure.READ_TOOLS or tool == "fs_view_image":
        return f"Read {target}" if target else "Read a file"
    if tool in failure.SEARCH_TOOLS:
        return "Searched the files"
    if tool in failure.COMMIT_TOOLS:
        return f"Committed {target}" if target else "Made a commit"
    if tool in failure.WRITE_TOOLS:
        return f"Wrote {target}" if target else "Wrote a file"
    if tool in failure.RUN_TOOLS:
        return f"Ran {target}" if target else "Ran a command"
    if tool in ("web_fetch", "web_search"):
        return f"Looked up {target}" if target else "Looked something up"
    if tool == "delegate":
        return "Asked another AI helper"
    if tool == "agent_spawn":
        return "Sent a helper to look"
    if tool == "ask_owner":
        return "Asked you something"
    if tool in ("todo_write", "todo_update", "todos"):
        return "Updated its list"
    return f"Used {_clean(tool, 40)}"


def _line(event: dict[str, Any]) -> tuple[str, bool] | None:
    """(words, went well) for an event worth a line, or None."""
    kind, data = str(event.get("kind") or ""), event.get("data") if isinstance(event.get("data"), dict) else {}
    if kind == "run.tool":
        result = data.get("result") if isinstance(data.get("result"), dict) else {}
        ok = result.get("ok") is True
        words = _words(str(data.get("tool") or ""), str(data.get("target") or ""))
        if data.get("subagent"):
            words = f"Helper: {words[0].lower()}{words[1:]}"
        return (words if ok else f"{words}: {_clean(result.get('error') or 'failed', 100)}"), ok
    if kind == "run.check":
        return f"Checked `{_clean(data.get('command'), 80)}`: {'passed' if data.get('ok') else 'did not pass'}", data.get("ok") is True
    if kind == "run.paused":
        return "Waited for your own run", True
    if kind == "run.model_retry":
        return "The model did not answer; asked again", False
    if kind == "run.model_fallback":
        return f"Changed to another model ({_clean(data.get('to'), 60)})", False
    if kind == "run.steer":
        return "Read what you added", True
    return None


def _whole(event: dict[str, Any]) -> dict[str, Any]:
    """The event with the shapes the rest of this file expects, whatever was recorded."""
    data = event.get("data")
    data = dict(data) if isinstance(data, dict) else {}
    result = data.get("result")
    result = dict(result) if isinstance(result, dict) else {}
    result["ok"] = result.get("ok") is True
    result["data"] = result.get("data") if isinstance(result.get("data"), dict) else {}
    arguments = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
    result["error"] = str(result.get("error") or "").removeprefix("ToolError: ")
    target = data.get("target") or arguments.get("path") or ""
    return {
        **event, "data": {**data, "tool": str(data.get("tool") or ""), "arguments": arguments, "target": str(target), "result": result}
    }


def _changed(events: Sequence[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for event in events:
        data = event.get("data") or {}
        if event.get("kind") != "run.tool" or data.get("tool") not in failure.WRITE_TOOLS:
            continue
        result = data.get("result") or {}
        path = _clean((result.get("data") or {}).get("path") or data.get("target") or "", 200)
        if result.get("ok") and path and path not in out:
            out.append(path)
    return out


def review(row: dict[str, Any], events: Sequence[dict[str, Any]], approvals: Sequence[dict[str, Any]]) -> dict[str, Any]:
    events = [_whole(event) for event in events]
    started = next((e.get("data") or {} for e in events if e.get("kind") == "run.started"), {})
    ended = next((e.get("data") or {} for e in reversed(events) if e.get("kind") in ("run.done", "run.failed", "run.cancelled")), {})
    first = _when(row.get("created_at"))
    # A run still going has not been updated since it began; its latest event says how far it is.
    moments = [when for when in (_when(row.get("updated_at")), *(_when(e.get("created_at")) for e in events)) if when]
    last = max(moments) if moments else None
    status = str(row.get("status") or "")
    reason = str(row.get("reason") or "")

    timeline: list[dict[str, Any]] = []
    for event in events:
        line = _line(event)
        if line is None:
            continue
        at = _when(event.get("created_at"))
        if timeline and timeline[-1]["what"] == line[0]:
            timeline[-1]["times"] += 1
            continue
        if len(timeline) >= MAX_TIMELINE:
            timeline.append({"at": None, "what": "… the rest is not shown", "ok": True, "times": 1})
            break
        timeline.append({
            "at": round((at - first).total_seconds()) if at and first else None,
            "what": line[0], "ok": line[1], "times": 1,
        })

    asked = [
        {"what": _clean(item.get("target") or item.get("tool") or item.get("kind")), "kind": str(item.get("kind") or ""),
         "tool": str(item.get("tool") or ""), "answer": _DECIDED.get(str(item.get("status") or ""), _clean(item.get("status"), 30))}
        for item in approvals
    ]
    changed = _changed(events)
    notes, advice = _what_went_wrong(status, reason, events, asked, changed)
    failure_class = (
        failure.classify_run_failure(reason, events)
        if status == "failed" or _timed_out(status, reason)
        else ""
    )
    usage = ended.get("usage") if isinstance(ended.get("usage"), dict) else {}
    return {
        "ok": True,
        "run_id": _clean(row.get("id"), 80),
        "prompt": _clean(row.get("prompt"), 400),
        "status": status,
        "failure_class": failure_class,
        "ending": failure.friendly_reason(reason) if status == "failed" or _timed_out(status, reason) else {
            "succeeded": "It finished.", "cancelled": "You stopped it.", "running": "It is still working.",
        }.get(status, "It has not finished."),
        "model": _clean(started.get("model"), 80),
        "seconds": max(0, round((last - first).total_seconds())) if first and last else None,
        "steps": int(_number(ended.get("steps"))) if ended else sum(e.get("kind") == "run.tool" for e in events),
        "tokens": int(_number(usage.get("prompt")) + _number(usage.get("completion"))),
        "timeline": timeline,
        "changed": changed,
        "asked": asked,
        "notes": notes,
        "advice": advice,
    }


def _timed_out(status: str, reason: str) -> bool:
    return status == "cancelled" and reason.lower().startswith("timed out after")


def _what_went_wrong(
    status: str, reason: str, events: Sequence[dict[str, Any]], asked: list[dict[str, Any]], changed: list[str]
) -> tuple[list[str], list[str]]:
    notes: list[str] = []
    advice: list[str] = []
    calls = [e.get("data") or {} for e in events if e.get("kind") == "run.tool"]
    failed = [c for c in calls if not (c.get("result") or {}).get("ok")]

    same: Counter[tuple[str, str]] = Counter()
    targets: dict[tuple[str, str], str] = {}
    for call in calls:
        key = (call["tool"], hashlib.sha256(json.dumps(call["arguments"], sort_keys=True, default=str).encode()).hexdigest())
        same[key] += 1
        targets.setdefault(key, call["target"])
    for key, times in same.most_common(3):
        if times < REPEAT:
            break
        words = _words(key[0], targets[key])
        notes.append(f"It did the same thing {times} times: {words[0].lower()}{words[1:]}.")
    if any("did the same thing" in note for note in notes):
        advice.append("Say which file and which part you mean, and what the result should look like; it was searching for that.")

    if failed:
        errors = Counter(_clean(re.sub(r"\d+", "N", str((c.get("result") or {}).get("error") or "failed")), 100) for c in failed)
        top, times = errors.most_common(1)[0]
        noun = "action" if len(calls) == 1 else "actions"
        which = f"most often ({times}×)" if times > 1 else "for example"
        notes.append(f"{len(failed)} of its {len(calls)} {noun} failed; {which}: {top}")

    writes = Counter(str(c.get("target") or "") for c in calls
                     if c.get("tool") in failure.WRITE_TOOLS and (c.get("result") or {}).get("ok"))
    for target, times in writes.most_common(2):
        if times >= REWRITE and target:
            notes.append(f"It rewrote {_clean(target, 80)} {times} times.")

    refused = [item for item in asked if item["answer"] in ("refused", _DECIDED["expired"])]
    for item in refused[:3]:
        notes.append(f"It asked for {item['what'] or 'something'} and was {item['answer']}.")
    if refused and status != "succeeded":
        advice.append("It needed something that was not allowed. Allow it next time, or say how to do without it.")

    checks = [e.get("data") or {} for e in events if e.get("kind") == "run.check"]
    if checks and not checks[-1].get("ok"):
        notes.append(f"Its check `{_clean(checks[-1].get('command'), 80)}` did not pass after {len(checks)} tries.")
        advice.append("Ask for one failing test at a time, and paste what it says.")
    retries = sum(e.get("kind") == "run.model_retry" for e in events)
    if retries:
        notes.append(f"The model did not answer {retries} time{'s' if retries != 1 else ''} and was asked again.")
    rambled = sum(e.get("kind") == "run.rambled" for e in events)
    if rambled:
        notes.append(f"It went back and forth without doing anything {rambled} time{'s' if rambled != 1 else ''} and was stopped.")
        advice.append("Check that what you asked for is possible with the limits you gave it.")
    waited = [e.get("data") or {} for e in events if e.get("kind") == "run.resumed"]
    if waited:
        notes.append(f"It waited {round(_number(waited[-1].get('waited_s')))} seconds for your own run.")

    end = next((e.get("data") or {} for e in reversed(events) if e.get("kind") in ("run.done", "run.failed")), {})
    text = str(end.get("text") or "")
    if "Check: this answer says it wrote file(s) that are not in the workspace" in text:
        notes.append("Its answer named files that were not there.")
    if "so they may be made up" in text:
        notes.append("Its page has details nobody gave it; the answer lists them.")
        advice.append("Give the real prices, phone number, address and hours in your message, or ask for blanks.")
    low = reason.lower()
    if status == "failed" or _timed_out(status, reason):
        if low.startswith(("step budget spent", "runtime budget spent", "timed out after")):
            advice.append("Ask for a smaller piece first, or let it run longer.")
        elif low.startswith("tool_loop") and not advice:
            advice.append("Say which file and which part you mean; it was going round in circles.")
        elif low.startswith("model returned no text") and not advice:
            advice.append("Ask again in one short sentence; the model gave nothing back.")
    if status == "succeeded" and not changed and not calls:
        notes.append("It answered without looking at any file.")
    return notes, list(dict.fromkeys(advice))[:2]


def load(path: Path, run_id: str = "") -> dict[str, Any] | None:
    """The review of one run, or of the latest, read from the store's file without changing it."""
    if not path.is_file():
        return None
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        where, args = ("WHERE id = ?", (run_id,)) if run_id else ("ORDER BY created_at DESC, rowid DESC LIMIT 1", ())
        row = connection.execute(f"SELECT * FROM runs {where}", args).fetchone()
        if row is None:
            return None
        events = []
        for item in connection.execute("SELECT kind, data, created_at FROM run_events WHERE run_id = ? ORDER BY seq", (row["id"],)):
            events.append({"kind": item["kind"], "data": _json(item["data"]), "created_at": item["created_at"]})
        asked = [
            {**dict(item), "tool": str(_json(item["payload"]).get("tool") or "")}
            for item in connection.execute(
                "SELECT kind, target, status, payload FROM approvals WHERE run_id = ? ORDER BY created_at", (row["id"],))
        ]
        return review(dict(row), events, asked)
    finally:
        connection.close()


def _json(value: object) -> dict[str, Any]:
    try:
        found = json.loads(str(value or "{}"))
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def text(found: dict[str, Any]) -> str:
    """The review for a terminal."""
    took = f", {found['seconds']} s" if found["seconds"] is not None else ""
    out = [f"{found['run_id']}: {found['prompt']}", f"{found['ending']} ({found['model'] or 'model not recorded'}, {found['steps']} steps{took})", ""]
    for item in found["timeline"]:
        at = f"{item['at']:>5} s" if item["at"] is not None else "       "
        times = f" ×{item['times']}" if item["times"] > 1 else ""
        out.append(f"  {at}  {' ' if item['ok'] else '!'} {item['what']}{times}")
    for title, lines in (
        ("Changed", found["changed"]),
        ("Asked", [f"{item['what']}: {item['answer']}" for item in found["asked"]]),
        ("What went wrong", found["notes"]),
        ("Next time", found["advice"]),
    ):
        if lines:
            out += ["", f"{title}:", *(f"  - {line}" for line in lines)]
    return "\n".join(out)

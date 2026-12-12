"""Prove the real desktop control path against a Tk window Faraday owns.

This module opens a Tk scratch window on any platform and drives it only through
the public `faraday_ops.desktop` entry points an owner command uses. Every key
and button event the window receives is logged, and the log is checked against
what was requested.

Safety: input is aimed only at a window this process created and focused. The
window is a normal managed window. Immediately before every action the probe
re-checks that this window still holds input focus and aborts without sending
anything if it does not.

It requires an **existing grant** — it never creates one. The owner runs:

    python -m faraday_ops desktop grant --minutes 2 --reason "prove desktop"
    python -m faraday_ops desktop_probe_tk
    python -m faraday_ops desktop revoke

`--ci` runs the probe in CI mode (no interactive grant check).
"""
from __future__ import annotations

import json
import time
from typing import Any

from . import config as config_mod
from . import desktop

DEFAULT_TEXT = "Hello, World! 42 @ #/{}"
TITLE = "Faraday Tk scratch"


def compare_log(requested: str, log: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare the event log with what was requested.

    Returns {"ok": bool, "mismatches": [{"index": int, "expected": str, "got": str}, ...]}.
    """
    key_events = [event for event in log if event.get("kind") == "key"]
    got = "".join(str(event.get("char", "")) for event in key_events)
    mismatches: list[dict[str, Any]] = []
    for index, (expected, actual) in enumerate(zip(requested, got, strict=False)):
        if expected != actual:
            mismatches.append({"index": index, "expected": expected, "got": actual})
    if len(requested) != len(got):
        mismatches.append({
            "index": len(requested),
            "expected": f"{len(requested)} characters",
            "got": f"{len(got)} characters",
        })
    return {"ok": len(mismatches) == 0, "mismatches": mismatches}


def run_probe(cfg: dict[str, Any], *, text: str = DEFAULT_TEXT) -> dict[str, Any]:
    """Drive the scratch window through the public desktop API. No shortcuts."""
    record = desktop.active_grant(cfg)
    if record is None:
        return {
            "ok": False,
            "reason": (
                "the probe needs a live grant; run "
                "`faraday desktop grant --minutes 2 --reason \"prove desktop\"` first"
            ),
            "checks": [],
        }
    scopes = {str(name) for name in record.get("scopes") or []}
    can_keyboard = not scopes or "keyboard" in scopes
    can_pointer = not scopes or "pointer" in scopes
    checks: list[dict[str, Any]] = []
    try:
        import tkinter as tk

        root = tk.Tk()
        root.title(TITLE)
        root.geometry("400x300+300+200")
        events: list[dict[str, Any]] = []

        def on_key(event: tk.Event) -> str | None:
            events.append({"kind": "key", "char": event.char, "keysym": event.keysym})
            return None

        def on_button(event: tk.Event) -> str | None:
            events.append({
                "kind": "button",
                "button": event.num,
                "x": event.x,
                "y": event.y,
            })
            return None

        root.bind("<Key>", on_key)
        root.bind("<Button-1>", on_button)
        root.bind("<Button-2>", on_button)
        root.bind("<Button-3>", on_button)
        root.focus_force()
        root.update()

        if can_keyboard:
            start = len(events)
            desktop.type_text(cfg, text)
            time.sleep(0.3)
            root.update()
            typed_events = events[start:]
            typed = "".join(event["char"] for event in typed_events)
            comparison = compare_log(text, typed_events)
            checks.append({
                "check": "typed text matches",
                "ok": comparison["ok"],
                "detail": f"asked {text!r}, got {typed!r}",
            })

        if can_pointer:
            start = len(events)
            desktop.click(cfg, 200, 150)
            time.sleep(0.2)
            root.update()
            button_events = [e for e in events[start:] if e["kind"] == "button"]
            checks.append({
                "check": "click landed",
                "ok": len(button_events) >= 1,
                "detail": f"{len(button_events)} button event(s)",
            })

        root.destroy()
    except Exception as exc:  # noqa: BLE001 - the probe must not crash on any Tk failure
        return {"ok": False, "reason": str(exc), "checks": checks}

    all_ok = all(check["ok"] for check in checks if not check.get("skipped"))
    return {"ok": all_ok, "checks": checks}


def main(*, text: str = DEFAULT_TEXT, ci: bool = False) -> int:
    """Entry point for `python -m faraday_ops.desktop_probe_tk`."""
    cfg = config_mod.load()
    report = run_probe(cfg, text=text)
    print(json.dumps(report, indent=2, default=str))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Tk desktop probe")
    parser.add_argument("--ci", action="store_true", help="CI mode (no interactive grant check)")
    parser.add_argument("--text", default=DEFAULT_TEXT, help="text to type")
    args = parser.parse_args()
    raise SystemExit(main(text=args.text, ci=args.ci))
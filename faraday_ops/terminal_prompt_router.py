"""G9 — Terminal prompt boss router.

Classify a terminal prompt as harmless (handled by the boss) or sensitive /
destructive / unknown (escalated to the owner).  The ``route_terminal_prompt``
helper also records the escalation in the needs-owner queue and sends a D6
proactive-ping so the owner is notified immediately.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from . import needs_owner
from . import proactive_pings


# ------------------------------------------------------------------ patterns

# Sensitive / destructive keywords — checked FIRST (fail-closed).
_SENSITIVE_PATTERNS = [
    r"password",
    r"passphrase",
    r"\bpin\b",
    r"\botp\b",
    r"\btwo-factor\b",
    r"\b2fa\b",
    r"\bsudo\b",
    r"rm\s+-+rf\b",
    r"\bdelete\b",
    r"\bdestroy\b",
    r"drop\s+table\b",
    r"force\s+push\b",
    r"\bformat\b",
    r"overwrite\s+production\b",
    r"\bpay\b",
    r"\bpurchase\b",
    r"\bsecret\b",
    r"\btoken\b",
    r"\bkey\b",
]

# Harmless prompts that the boss can answer directly.
_HARMLESS_PROMPTS: list[tuple[str, str]] = [
    ("press enter to continue", "\n"),
    ("press any key to continue", "\n"),
    ("hit enter", "\n"),
    (r"continue?\s*\[y/n\]", "y\n"),
    (r"proceed with install?\s*\[y/n\]", "y\n"),
    (r"ok to proceed?\s*\(y\)", "y\n"),
]


def classify_terminal_prompt(prompt_text: str) -> tuple[str, str]:
    """Classify a terminal prompt.

    Returns ``(handler, answer)`` where *handler* is ``"boss"`` or ``"owner"``
    and *answer* is the text to feed back (or ``None`` when escalated).
    """
    lower = prompt_text.lower()

    # 1. Sensitive / destructive — fail closed.
    for pat in _SENSITIVE_PATTERNS:
        if re.search(pat, lower):
            return ("owner", "Sensitive or destructive confirmation requires the owner.")

    # 2. Harmless allow-listed prompts.
    for pattern, answer in _HARMLESS_PROMPTS:
        if re.search(pattern, lower):
            return ("boss", answer)

    # 3. Anything else — fail closed to owner.
    return ("owner", "Unrecognized terminal prompt requires the owner.")


def route_terminal_prompt(
    cfg: dict[str, Any],
    prompt_text: str,
    *,
    task_title: str = "",
    now: datetime | None = None,
    notifier: Any = None,
    push_callback: Any = None,
) -> dict[str, Any]:
    """Route a terminal prompt through the boss / owner pipeline.

    Returns a dict with keys ``handled_by``, ``answer`` and ``needs_owner_id``.
    """
    handler, answer = classify_terminal_prompt(prompt_text)

    if handler == "boss":
        return {
            "handled_by": "boss",
            "answer": answer,
            "needs_owner_id": "",
        }

    # Escalate to owner.
    rec = needs_owner.record(
        cfg,
        kind="terminal_prompt",
        title=f"Terminal prompt: {task_title or 'waiting'}",
        detail=prompt_text[:500],
    )
    item = rec.get("item") or {}
    needs_owner_id = str(item.get("id", ""))

    proactive_pings.send_proactive_ping(
        "needs_decision",
        title=task_title or "Terminal prompt waiting",
        detail=prompt_text[:300],
        cfg=cfg,
        now=now,
        notifier=notifier,
        push_callback=push_callback,
    )

    return {
        "handled_by": "owner",
        "answer": None,
        "needs_owner_id": needs_owner_id,
    }

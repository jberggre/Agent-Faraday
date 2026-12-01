"""An answer that says something is about to be done, when the answer is the end of the run.

A small model ends with "I am executing `hostname`..." and makes no call; the person waits for nothing. Only
plain present and future promises of work by the model itself count.
"""
from __future__ import annotations

import re

_DO = r"(?:run|execute|check|perform|gather|look (?:at|up|into)|fetch|inspect|read|search|provide|get back|retrieve|test)"
_DOING = r"(?:running|executing|checking|performing|gathering|looking (?:at|up|into)|fetching|inspecting|reading|searching|retrieving)"
_MADE = re.compile(
    rf"\bplease wait\b[^.\n]{{0,40}}\bwhile I\b"
    rf"|\bI(?: am|'m) (?:now |currently )?{_DOING}\b"
    rf"|\bI(?: will|'ll) (?:now |first )?{_DO}\b[^.\n]{{0,80}}\b(?:now|next response|once|and (?:get back|report|then)|for you)\b"
    rf"|\blet me (?:now |first |just )?{_DO}\b[^.\n]{{0,60}}\b(?:now|first|for you)\b",
    re.I,
)
_OFFER = re.compile(r"\b(?:if|when|once|whenever) you\b[^.\n]{0,60}$", re.I)
ASK = (
    "You said you would do something, but nothing was run: your answer had no tool call. Make the tool call now if you "
    "need it, or answer in full from what you know, without promising anything."
)


def made(text: str) -> bool:
    value = str(text or "").replace("’", "'")
    value = re.sub(r"```.*?```", " ", value, flags=re.S)
    return any(not _OFFER.search(value[: match.start()].rsplit("\n", 1)[-1]) for match in _MADE.finditer(value))

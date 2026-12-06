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


GAVE_UP_ASK = (
    "You said you cannot do or find that, without looking first. "
    "Use a tool to look (such as made_things, fs_list, or fs_search) before answering, "
    "or explain what you checked."
)

_GAVE_UP = re.compile(
    r"(?:"
    r"\bI\s+(?:can't|cannot|can not|couldn't|could not)\s+"
    r"(?:move|find|see|do\s+that|list|access|open|read|copy|get|show)\b"
    r"|\bI(?:'m|\s+am)\s+unable\s+to\b"
    r"|\bI\s+(?:don't|do not)\s+have\s+(?:access|a\s+way)\b"
    r"|\bthere\s+is\s+no\s+way\s+(?:for\s+me\s+)?to\b"
    r")",
    re.I,
)
_LOOKED_ALREADY = re.compile(
    r"\bI\s+(?:looked|ran\s+the\s+search|searched|checked|found)\b",
    re.I,
)
_REAL_REFUSAL = re.compile(
    r"\b(?:passwords?|api\s*keys?|keys?|secrets?|tokens?|credentials?|repository\s+history)\b",
    re.I,
)


def gave_up(text: str) -> bool:
    """Return True when a short reply claims it cannot do/find something without having looked."""
    value = str(text or "").replace("’", "'").strip()
    if not value or len(value) > 1000:
        return False
    if _LOOKED_ALREADY.search(value) or _REAL_REFUSAL.search(value):
        return False
    return bool(_GAVE_UP.search(value))


LOOK_AT_MADE_ASK = (
    "The owner is asking where the models, prints or previews Faraday made are, or how to look at them. Call "
    "`made_things` first, then answer only from what it shows: the review folder, what is in each thing's folder "
    "(a .png preview opens in any image viewer, a model file in any viewer). Do not invent a page, gallery, viewer "
    "or step that no tool result showed, and do not change or add project files: this is a question, so answer it in words."
)

_MADE_WORDS = r"(?:models?|prints?|previews?|designs?|stl s?|things)"
_ABOUT_MADE = re.compile(
    r"\b(?:inspect|open|view|see|look\s+at|check|review|examine|find)\b[^.?\n]{0,30}\b(?:them|those|these)\b"
    r"|\bwhere\s+(?:are|did|do|is|can\s+i\s+find)\b[^.?\n]{0,30}\b(?:them|those|these|"
    + _MADE_WORDS
    + r")\b"
    r"|\bhow\s+(?:do|can|should)\s+i\s+(?:inspect|open|view|see|look\s+at)\b[^.?\n]{0,30}\b(?:them|those|these)\b",
    re.I,
)


def asks_about_made(prompt: str) -> bool:
    """True when a short request asks where Faraday's made things are or how to look at them."""
    value = str(prompt or "").replace("’", "'").strip()
    return 0 < len(value) <= 200 and bool(_ABOUT_MADE.search(value))

"""Prices, phone numbers, addresses and hours a run wrote that nobody gave it.

A small model asked for a page fills the gaps with details that look real, and two rules telling it not to
were ignored four times out of four (2026-12-01). This reads what was written instead. It says where a detail
did not come from; it cannot say whether it is right.
"""
from __future__ import annotations

import html
import re
from collections.abc import Iterable
from pathlib import Path

PAGES = {".html", ".htm", ".md", ".txt", ".vue", ".svelte", ".jsx", ".tsx"}
READS = {"fs_read", "fs_search", "web_fetch", "web_search", "mcp_call", "session_search", "shell_run", "git_diff",
         "git_log", "memory_search", "ask_owner"}
MAX_FILE = 400_000
MAX_SEEN = 2_000_000
MAX_SHOWN = 12

_STREET = r"(?:Street|St|Avenue|Ave|Road|Rd|Lane|Ln|Drive|Dr|Boulevard|Blvd|Square|Court|Ct|Place|Pl)"
_DETAILS = (
    re.compile(r"[$€£]\s?\d[\d,]*(?:\.\d{1,2})?"),
    re.compile(r"(?<![\w.])(?:\+?\d{1,3}[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\w)"),
    re.compile(r"(?<!\w)\d{3}-\d{4}(?![\w-])"),
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    re.compile(r"(?<![\w:])\d{1,2}(?::\d{2})?\s?(?:am|pm|a\.m\.|p\.m\.)(?!\w)", re.I),
    re.compile(rf"(?<!\w)\d{{1,5}} (?:[A-Z][\w'.]*\s){{1,3}}{_STREET}\b"),
    re.compile(r"(?i:\b(?:since|est\.?|established(?: in)?|founded in)\s+)((?:18|19|20)\d\d)\b"),
    re.compile(r"(?<![\w.])\d[\d,]*\+? (?:happy |satisfied )?(?:customers|clients|reviews|users)\b", re.I),
)
_HIDDEN = re.compile(r"<(script|style)\b.*?</\1\s*>|<!--.*?-->|\{/\*.*?\*/\}", re.I | re.S)


def _visible(name: str, text: str) -> str:
    if Path(name).suffix.lower() in (".md", ".txt"):
        return text
    # A link's address is as public as its text.
    links = " ".join(re.findall(r"(?:tel|mailto):([^\"'?>\s]+)", text))
    return html.unescape(re.sub(r"<[^>]+>", " ", _HIDDEN.sub(" ", text))) + " " + links


def _plain(value: str) -> str:
    """The same detail written another way is the same: `$4` and `$4.00`, `9 AM` and `9am`."""
    out = re.sub(r"[\s().,]+(?!\d)|[\s()-]+|(?<=\d),(?=\d)", "", value.casefold())
    out = re.sub(r"[.](?=m)", "", out)
    return re.sub(r"(?<=\d)(?:\.00|:00)(?=$|[ap]m)", "", out)


def _found(text: str) -> list[str]:
    out: list[str] = []
    taken: list[tuple[int, int]] = []
    for pattern in _DETAILS:
        for match in pattern.finditer(text):
            span = match.span()
            if any(span[0] < end and start < span[1] for start, end in taken):
                continue  # the last seven digits of a longer number
            taken.append(span)
            out.append((match.group(1) if match.lastindex else match.group(0)).strip(" .,"))
    return out


def details(files: Iterable[str], workspace: Path, known: str) -> list[tuple[str, str]]:
    """(detail, file) for what is in the pages this run wrote and in nothing it was given."""
    given = {_plain(value) for value in _found(known)} | {_plain(value.rstrip(".,")) for value in re.findall(r"[\w$€£@.:,+-]+", known)}
    digits = re.sub(r"\D", "", known)
    words = " ".join(known.casefold().split())
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name in files:
        path = Path(workspace) / name
        try:
            if path.suffix.lower() not in PAGES or path.is_symlink() or path.stat().st_size > MAX_FILE:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for value in _found(_visible(name, text)):
            plain = _plain(value)
            number = re.sub(r"\D", "", value)
            phone = len(number) >= 7 and "@" not in value and value[0] not in "$€£"
            named = value[0].isdigit() and " ".join(value.casefold().split()) in words
            if plain in seen or plain in given or named or (phone and number in digits):
                continue
            seen.add(plain)
            out.append((value, name))
    return out


def warning(found: list[tuple[str, str]]) -> str:
    shown = ", ".join(f"`{value}`" for value, _name in found[:MAX_SHOWN])
    more = f" and {len(found) - MAX_SHOWN} more" if len(found) > MAX_SHOWN else ""
    names = ", ".join(f"`{name}`" for name in dict.fromkeys(name for _value, name in found))
    return (
        f"\n\nCheck before you publish {names}: these details are in what was written but not in anything you gave "
        f"Faraday or that it read, so they may be made up: {shown}{more}."
    )

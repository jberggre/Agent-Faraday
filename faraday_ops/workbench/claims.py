"""Check an answer's "I wrote X" claims against the workspace.

A small local model once finished a run saying it had prepared a report file that was never
created. The check is deliberately narrow: a file name counts as a claim only when a
creation verb sits just before it, and only relative paths inside the workspace are probed.
"""

from __future__ import annotations

import re
from pathlib import Path

_VERBS = r"(?:wrote|written|created|prepared|saved|generated|added|updated|produced)"
# A creation verb, then up to a few words, then a file name with an extension. Names may be
# wrapped in backticks, asterisks or quotes.
_CLAIM = re.compile(
    rf"\b{_VERBS}\b[^.\n`*\"']{{0,40}}?[`*\"']*([A-Za-z0-9_][A-Za-z0-9_./-]*\.[A-Za-z0-9]{{1,6}})\b",
    re.IGNORECASE,
)


def missing_claimed_files(text: str, workspace: Path) -> list[str]:
    seen: list[str] = []
    root = Path(workspace)
    for match in _CLAIM.finditer(str(text or "")):
        name = match.group(1)
        if name in seen or name.startswith(("/", "~")) or ".." in Path(name).parts:
            continue
        seen.append(name)
    return [name for name in seen if not (root / name).exists()]


def warning(missing: list[str]) -> str:
    names = ", ".join(f"`{name}`" for name in missing)
    return (
        "\n\nCheck: this answer says it wrote file(s) that are not in the workspace: "
        f"{names}. Treat that part as not done."
    )


# "I added the tests to tests/test_a.py": what a run says it changed. Measured 2026-12-01: after two model time-outs
# a run ended "succeeded" saying it had added two tests, and had changed nothing.
_CHANGED = re.compile(
    r"\b(?:I(?:'ve| have)?|I've)\s+(?:now\s+|also\s+|just\s+)?"
    r"(?:added|wrote|written|created|updated|changed|edited|fixed|modified|implemented|removed|renamed|moved|replaced)\b"
    r"(?:[^.\n]|\.(?=\S)){0,100}",  # a dot inside a file name is not the end of the sentence
    re.IGNORECASE,
)
_NAME = re.compile(r"[`*\"']?([A-Za-z0-9_][A-Za-z0-9_./-]*\.[A-Za-z0-9]{1,6})\b")
ASK_UNCHANGED = (
    "Your answer says you changed files, but no file was changed in this run. Make the change now with a tool call, "
    "or answer again saying plainly what is not done."
)


# Measured 2026-12-02: "**Changes made in `app.css`:** 1. Changed `font-weight: 700` → 600" from a run with no tool call.
_REPORTED = re.compile(
    r"(?im)^\W{0,8}(?:changes? made|files? (?:changed|edited|updated)|(?:\d+\.|[-*])\s*(?:\*\*[^*\n]{0,40}\*\*:?\s*)?"
    r"(?:changed|replaced|updated|added|removed|renamed|fixed|created|wrote|edited|modified)\b)"
)


def claimed_changes(text: str) -> list[str]:
    """File names an answer says this run changed: in the first person and the past, or as a list of changes made."""
    text = str(text or "")
    found: list[str] = []
    spans = [said.group(0) for said in _CHANGED.finditer(text)]
    if _REPORTED.search(text):
        spans.append(text)  # a report of changes: any file it names is claimed
    for span in spans:
        for name in _NAME.findall(span):
            if name not in found and not name.startswith(("/", "~")) and not re.fullmatch(r"[\d.]+", name):
                found.append(name)
    return found


def unchanged_warning() -> str:
    return "\n\nCheck: this answer says it changed files, but this run changed none. Treat it as not done."

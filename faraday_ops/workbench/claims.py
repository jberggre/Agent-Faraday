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

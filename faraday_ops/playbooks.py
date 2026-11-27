"""`DESKTOP_ACTIONS.md` — documented GUI recipes, discovered per directory.

A playbook is a list of steps a person could follow with a mouse. Faraday looks
for the file in the working directory and walks up to the git root, so a repo can
keep its recipes next to the code they operate on.

Format (deliberately boring, so a diff is readable):

    # Desktop actions

    ## export-invoice
    goal: export the open invoice as a PDF
    app: LibreOffice
    confirm_before_commit: true

    1. click "File"
    2. type "invoice-1042.pdf"
    3. key ctrl+s

`confirm_before_commit` is the checkpoint: the playbook fills the form and stops
before the irreversible action, leaving the last click to a person.

Nothing here executes a step. Parsing and discovery are pure; `drive` performs the
steps, inside a desktop grant.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FILENAME = "DESKTOP_ACTIONS.md"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
STEP_RE = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+(?P<body>.+)$")
KEY_RE = re.compile(r"^\s*(?P<key>[a-z_]+)\s*:\s*(?P<value>.*)$")
MAX_STEPS = 40


@dataclass(frozen=True)
class Step:
    index: int
    body: str

    def as_dict(self) -> dict[str, Any]:
        return {"index": self.index, "body": self.body}


@dataclass(frozen=True)
class Playbook:
    name: str
    goal: str = ""
    app: str = ""
    confirm_before_commit: bool = False
    steps: tuple[Step, ...] = ()
    meta: dict[str, str] = field(default_factory=dict)
    source: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "goal": self.goal,
            "app": self.app,
            "confirm_before_commit": self.confirm_before_commit,
            "steps": [step.as_dict() for step in self.steps],
            "meta": dict(self.meta),
            "source": self.source,
        }


class PlaybookError(ValueError):
    """The file exists and cannot be parsed into a usable recipe."""


def parse(text: str, *, source: str = "") -> list[Playbook]:
    books: list[Playbook] = []
    current: dict[str, Any] | None = None
    steps: list[Step] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.startswith("## "):
            if current is not None:
                current["steps"] = tuple(steps)
                books.append(Playbook(**current))
            name = line[3:].strip().lower().replace(" ", "-")
            if not NAME_RE.match(name):
                raise PlaybookError(f"{source}: unusable playbook name {name!r}")
            current = {"name": name, "source": source}
            steps = []
            continue
        if current is None:
            continue
        step_match = STEP_RE.match(line)
        if step_match:
            if len(steps) >= MAX_STEPS:
                raise PlaybookError(f"{source}: {current['name']} has more than {MAX_STEPS} steps")
            steps.append(Step(index=len(steps) + 1, body=step_match.group("body").strip()))
            continue
        key_match = KEY_RE.match(line)
        if key_match:
            key = key_match.group("key").strip()
            value = key_match.group("value").strip()
            if key == "confirm_before_commit":
                current["confirm_before_commit"] = value.lower() in ("true", "yes", "1", "on")
            elif key in ("goal", "app"):
                current[key] = value
            else:
                current.setdefault("meta", {})[key] = value
    if current is not None:
        current["steps"] = tuple(steps)
        books.append(Playbook(**current))
    return books


def find_file(cwd: str | os.PathLike[str] = ".") -> Path | None:
    """The nearest file, stopping at the git root (or the filesystem root)."""
    start = Path(cwd).resolve()
    for candidate in (start, *start.parents):
        target = candidate / FILENAME
        if target.is_file():
            return target
        if (candidate / ".git").exists():
            break
    return None


def discover(cwd: str | os.PathLike[str] = ".") -> dict[str, Any]:
    target = find_file(cwd)
    if target is None:
        return {"ok": True, "found": False, "path": "", "books": [], "reason": "no DESKTOP_ACTIONS.md"}
    try:
        text = target.read_text(encoding="utf-8")
        books = parse(text, source=str(target))
    except (OSError, PlaybookError) as exc:
        return {"ok": False, "found": True, "path": str(target), "books": [], "reason": str(exc)}
    return {
        "ok": True,
        "found": True,
        "path": str(target),
        "books": books,
        "reason": "" if books else "the file declares no ## playbook",
    }


def find(cwd: str | os.PathLike[str], name: str) -> Playbook | None:
    found = discover(cwd)
    for book in found["books"]:
        if book.name == name.strip().lower():
            return book
    return None

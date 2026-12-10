"""Parse a plan file into steps without losing ids, subheadings, code or the intro.

Defect (measured 2026-12-06, re-read 2026-12-10): the old parser in planrun.py
accepted only [A-Z]\\d+ ids, so "## S2b. Title" was skipped without a word; every
line matching ^#{1,6}\\s ended the current step, including a "### Details"
subheading and a "# install" comment inside a fenced code block; the text before
the first step (a plan's rules) was dropped; and a step's own "Until:" line was
ignored.

Rules here:
- A step heading is "## <id>. <title>" with id matching [A-Z]{1,2}\\d+[a-z]?,
  or "### Task <n>: <title>".
- Inside a fenced code block (``` or ~~~) no line is a heading.
- A heading of level 3 or deeper that is not a step heading stays in the body.
- A level-1 or level-2 heading that is not a step ends the current step.
- A "## " heading of the form "## <word>. <text>" whose word is not a valid id
  raises ValueError naming the line.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_ID = re.compile(r"[A-Z]{1,2}\d+[a-z]?")
_STEP_HEADING = re.compile(
    r"^##\s+(?P<ident>[A-Z]{1,2}\d+[a-z]?)\.\s+(?P<title>.+)$"
)
_TASK_HEADING = re.compile(
    r"^###\s+Task\s+(?P<num>\d+):\s+(?P<title>.+)$"
)
_HEADING = re.compile(r"^(#{1,6})\s")
_FENCE = re.compile(r"^\s*(?:```|~~~)")
_UNTIL = re.compile(r"^Until:\s*(.*)$")
_UNTIL_FILE = re.compile(r"^Until-file:\s*(.*)$")


@dataclass(frozen=True)
class Task:
    ident: str
    title: str
    body: str
    until: str = ""
    until_file: str = ""


def _is_step_heading(line: str) -> bool:
    return bool(_STEP_HEADING.match(line) or _TASK_HEADING.match(line))


def _step_ident(line: str) -> str:
    m = _STEP_HEADING.match(line)
    if m is None:
        m = _TASK_HEADING.match(line)
    assert m is not None
    return m.group("ident") if "ident" in m.re.groupindex else m.group("num")


def _step_title(line: str) -> str:
    m = _STEP_HEADING.match(line)
    if m is None:
        m = _TASK_HEADING.match(line)
    assert m is not None
    return m.group("title").strip()


def _first_step_index(lines: list[str]) -> int:
    """Index of the first step heading line, or len(lines) when there is none."""
    in_fence = False
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence and _is_step_heading(line):
            return i
    return len(lines)


def parse_intro(text: str) -> str:
    """Return the text before the first step heading, stripped, without a leading level-1 title line."""
    lines = text.splitlines()
    intro = lines[: _first_step_index(lines)]
    while intro and not intro[0].strip():
        intro.pop(0)
    if intro and re.match(r"^#\s", intro[0]):
        intro.pop(0)
    while intro and not intro[-1].strip():
        intro.pop()
    return "\n".join(intro).strip()


def parse_plan(text: str) -> list[Task]:
    """Parse a plan file into its steps.

    Raises ValueError naming the line when a "## " heading looks like a step
    ("## <word>. <text>") but its word is not a valid id.
    """
    tasks: list[Task] = []
    current: Task | None = None
    body_lines: list[str] = []
    in_fence = False

    def flush() -> None:
        nonlocal current, body_lines
        if current is not None:
            body = "\n".join(body_lines).strip()
            until = ""
            until_file = ""
            for line in body.split("\n"):
                m = _UNTIL.match(line.strip())
                if m:
                    until = m.group(1).strip()
                m = _UNTIL_FILE.match(line.strip())
                if m:
                    until_file = m.group(1).strip()
            if until and until_file:
                raise ValueError(f"step {current.ident} has both Until and Until-file")
            tasks.append(Task(ident=current.ident, title=current.title, body=body, until=until, until_file=until_file))
            current = None
            body_lines = []

    for line in text.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
            if current is not None:
                body_lines.append(line)
            continue
        if in_fence:
            if current is not None:
                body_lines.append(line)
            continue
        if _is_step_heading(line):
            flush()
            current = Task(ident=_step_ident(line), title=_step_title(line), body="")
            continue
        m = _HEADING.match(line)
        if m:
            level = len(m.group(1))
            if level <= 2:
                # A "## " heading shaped like a step but with a bad id is an error.
                if level == 2:
                    shaped = re.match(r"^##\s+(?P<word>\S+)\.\s", line)
                    if shaped and not _ID.fullmatch(shaped.group("word")):
                        raise ValueError(f"plan heading is not a valid step id: {line!r}")
                flush()
            # Level 3+ headings that are not step headings stay in the body.
            else:
                if current is not None:
                    body_lines.append(line)
            continue
        if current is not None:
            body_lines.append(line)

    flush()
    return tasks


def commit_message(task: Task) -> str:
    """Return the commit message for a task: title, plus a body when the step has a Why line.

    Reads the first line of task.body that, stripped, starts with ``Why:``.
    The text after ``Why:`` is stripped and becomes the body. With a non-empty
    body the message is ``f"{task.title}\\n\\n{body}"``; otherwise it is the
    title alone.
    """
    body = ""
    for line in task.body.split("\n"):
        stripped = line.strip()
        if stripped.startswith("Why:"):
            body = stripped[len("Why:"):].strip()
            break
    if body:
        return f"{task.title}\n\n{body}"
    return task.title
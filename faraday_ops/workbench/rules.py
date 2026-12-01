"""Project rules that name the files they are for, read only when such a file comes up.

Faraday's own (`.faraday/rules/*.md`) and the ones people already wrote for other tools: Claude Code
(`.claude/rules/*.md`), Cursor (`.cursor/rules/*.mdc`) and Copilot (`.github/instructions/*.instructions.md`).
They are followed only in a folder the owner has trusted; anywhere else they are not read at all.
"""
from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from pathlib import Path

# folder, ending, the setting that names files, and whether a rule without it is for every file
PLACES = (
    (".faraday/rules", ".md", ("paths", "globs"), True),
    (".claude/rules", ".md", ("paths",), True),
    (".cursor/rules", ".mdc", ("globs",), False),
    (".github/instructions", ".instructions.md", ("applyto",), False),
)
MAX_RULES = 60
MAX_LOOKED = 500  # files looked at in one place
MAX_FILE = 40_000
MAX_TEXT = 6_000  # one rule
MAX_RUN = 24_000  # all rules of one run
MAX_GLOBS = 40
FILE_TOOLS = frozenset({"fs_read", "fs_write", "fs_patch", "fs_multi_edit"})


@dataclass(frozen=True)
class Rule:
    name: str
    globs: tuple[str, ...]
    text: str

    def covers(self, path: str) -> bool:
        return any(_matches(_parts(glob), path.split("/")) for glob in self.globs)


def _parts(glob: str) -> list[str]:
    if "/" not in glob.rstrip("/"):
        glob = f"**/{glob}"  # `*.ts` is for every folder
    if glob.endswith("/"):
        glob += "**"
    return glob.split("/")


def _matches(pattern: list[str], path: list[str]) -> bool:
    """Part by part, so no pattern can take longer than its length times the path's."""
    reach = {0}  # how many parts of the path the pattern so far can cover
    for n, part in enumerate(pattern):
        if part == "**":
            # At the end it is everything below; before that it is any number of folders.
            first = min(reach, default=len(path) + 1)
            reach = set(range(first + (1 if n == len(pattern) - 1 else 0), len(path) + 1))
        else:
            reach = {at + 1 for at in reach if at < len(path) and _part(part, path[at])}
    return len(path) in reach


def _part(pattern: str, name: str) -> bool:
    """One folder or file name against a pattern with `*` and `?`; never more than one step back per star."""
    i = j = back = 0
    star = -1
    while j < len(name):
        if i < len(pattern) and pattern[i] == "*":
            star, back, i = i, j, i + 1
        elif i < len(pattern) and pattern[i] in ("?", name[j]):
            i, j = i + 1, j + 1
        elif star >= 0:
            back += 1
            i, j = star + 1, back
        else:
            return False
    return all(char == "*" for char in pattern[i:])


def _braces(glob: str) -> list[str]:
    """`*.{ts,tsx}` as two patterns."""
    parts = re.split(r"\{([^{}]*)\}", glob)
    choices = [[part] if n % 2 == 0 else part.split(",") for n, part in enumerate(parts)]
    return ["".join(item) for item in itertools.islice(itertools.product(*choices), MAX_GLOBS)]


def _clean(values: list[str]) -> tuple[str, ...]:
    out: list[str] = []
    for value in values:
        value = value.strip().strip("\"'").strip().removeprefix("./").lstrip("/")
        if value and len(value) <= 200 and value.count("*") <= 12:
            out += _braces(value)
    return tuple(dict.fromkeys(out[:MAX_GLOBS]))


def _split(value: str) -> list[str]:
    """Commas outside braces separate patterns."""
    return re.split(r",(?![^{}]*\})", value.strip().removeprefix("[").removesuffix("]"))


def parse(name: str, text: str, keys: tuple[str, ...], everywhere: bool) -> Rule | None:
    """One rule file. Its header is read by hand: an unquoted `*.ts` is not valid YAML, and is common."""
    head, body = "", text
    if text.startswith("---"):
        parts = re.split(r"^---\s*$", text, maxsplit=2, flags=re.M)
        if len(parts) == 3:
            head, body = parts[1], parts[2]
    values: list[str] = []
    always = False
    current = ""
    for line in head.splitlines():
        found = re.match(r"([A-Za-z_-]+)\s*:\s*(.*)$", line)
        if found:
            current, value = found.group(1).casefold(), found.group(2).strip()
            if current in keys and value:
                values += _split(value)
            always = always or (current == "alwaysapply" and value.casefold() == "true")
        elif current in keys and re.match(r"\s*-\s+", line):
            values += _split(re.sub(r"^\s*-\s+", "", line))
    globs = _clean(values)
    if not globs and (always or (everywhere and not values)):
        globs = ("**",)
    body = body.strip()
    if not globs or not body:
        return None
    if len(body) > MAX_TEXT:
        body = body[:MAX_TEXT] + f"\n[{name} cut at {MAX_TEXT} characters]"
    return Rule(name, globs, body)


def load(workspace: Path) -> list[Rule]:
    out: list[Rule] = []
    root = Path(workspace)
    for folder, ending, keys, everywhere in PLACES:
        place = root / folder
        if place.parent.is_symlink() or place.is_symlink() or not place.is_dir():
            continue
        for path in sorted(itertools.islice(place.rglob(f"*{ending}"), MAX_LOOKED)):
            if len(out) >= MAX_RULES:
                return out
            try:
                inside = path.resolve().is_relative_to(root.resolve())
                if not inside or path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE:
                    continue
                rule = parse(path.relative_to(root).as_posix(), path.read_text(encoding="utf-8", errors="replace"), keys, everywhere)
            except OSError:
                continue
            if rule is not None:
                out.append(rule)
    return out


class Given:
    """The rules of one run: each is given once, with the first file it is for."""

    def __init__(self, rules: list[Rule]) -> None:
        self.left = list(rules)
        self.room = MAX_RUN

    def note(self, path: str) -> str:
        """What to add to a tool's answer about `path`, or ''."""
        out = []
        for rule in [rule for rule in self.left if rule.covers(path)]:
            if len(rule.text) > self.room:
                continue
            self.left.remove(rule)
            self.room -= len(rule.text)
            out.append(f"\n[Project rule {rule.name}, for files like this one. Follow it:]\n{rule.text}\n")
        return "".join(out)

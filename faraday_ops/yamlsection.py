"""Change named entries of one top-level mapping in a YAML file, keeping every other line as it is.

A settings file is the owner's: it holds comments and an order that writing it whole would lose. The
text is edited, then both versions are parsed, and anything but exactly the intended change is refused.
"""
from __future__ import annotations

import json
import re
from typing import Any

import yaml

_KEY = re.compile(r"[A-Za-z0-9_-]+")


class YamlSectionError(ValueError):
    pass


def load(text: str) -> dict[str, Any]:
    try:
        data = yaml.safe_load(text) if text.strip() else {}
    except (yaml.YAMLError, RecursionError, ValueError) as exc:
        raise YamlSectionError(f"not valid YAML ({str(exc).splitlines()[0]})") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise YamlSectionError("not a YAML mapping")
    return data


def _entry(key: str, value: dict[str, Any], indent: int) -> list[str]:
    """One entry as lines; every value is written as JSON, which YAML reads the same."""
    pad, inner = " " * indent, " " * (indent * 2)
    return [f"{pad}{key}:\n", *(f"{inner}{k}: {json.dumps(v, ensure_ascii=True)}\n" for k, v in value.items())]


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def change(text: str, section: str, want: dict[str, Any]) -> str:
    """`text` with `section` holding exactly `want`. Only the entries that differ are touched."""
    data = load(text)
    current = data.get(section) or {}
    if not isinstance(current, dict):
        raise YamlSectionError(f"{section!r} is not a mapping")
    gone = [key for key in current if want.get(key) != current[key]]
    put = {key: value for key, value in want.items() if current.get(key) != value}
    for key in [*gone, *put]:
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise YamlSectionError("an entry name cannot be written")
    lines = text.splitlines(keepends=True)
    if text.strip() == "{}":
        lines = []
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    name = re.compile(rf"(['\"]?){re.escape(section)}\1\s*:")
    heads = [i for i, line in enumerate(lines) if name.match(line)]
    if len(heads) > 1:
        raise YamlSectionError(f"{section!r} is there twice")
    if not heads:
        if put:
            lines += [f"{section}:\n"] + [line for key, value in put.items() for line in _entry(key, value, 2)]
    else:
        head = heads[0]
        end = head + 1
        while end < len(lines) and (not lines[end].strip() or lines[end].startswith((" ", "#"))):
            end += 1
        # Blank lines and comments after the last entry belong to whatever follows.
        while end > head + 1 and (not lines[end - 1].strip() or lines[end - 1].startswith("#")):
            end -= 1
        body = lines[head + 1 : end]
        entries = [line for line in body if line.strip() and not line.lstrip().startswith("#")]
        indent = _indent(entries[0]) if entries else 2
        for key in gone:
            starts = [
                i for i, line in enumerate(body)
                if _indent(line) == indent and re.match(rf"['\"]?{re.escape(key)}['\"]?\s*:", line.strip())
            ]
            if len(starts) != 1:
                raise YamlSectionError(f"{key!r} could not be found to change")
            stop = starts[0] + 1
            while stop < len(body) and body[stop].strip() and _indent(body[stop]) > indent:
                stop += 1
            del body[starts[0] : stop]
        new = [line for key, value in put.items() for line in _entry(key, value, indent)]
        comment = re.search(r"\s#.*$", lines[head].rstrip("\n"))
        note = comment.group(0) if comment else ""
        left = [line for line in body if line.strip() and not line.lstrip().startswith("#")]
        if not entries:  # `section: {}`, `section: null` or `section:`
            lines[head] = f"{section}:{note}\n" if new else lines[head]
        elif not left and not new:
            lines[head] = f"{section}: {{}}{note}\n"
        lines[head + 1 : end] = body + new
    done = "".join(lines)
    expected = dict(data)
    if section in data or want:
        expected[section] = want
    try:
        after = load(done)
    except YamlSectionError as exc:
        raise YamlSectionError("the file is written in a way that cannot be changed safely") from exc
    if after != expected and not (not want and {**after, section: after.get(section) or {}} == {**expected, section: {}}):
        raise YamlSectionError("the file is written in a way that cannot be changed safely")
    return done

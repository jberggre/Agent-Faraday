"""Approvals a plan asks for up front, and the subset the owner approved.

A plan run ends with an ``approvals`` block that lists every file it will change and
every command it will run. The owner ticks the ones they accept, and the build run
that follows goes ahead without asking only for those exact items. Anything not on
the list, a command that wants the network, the screen, delegation and questions
still ask as usual. Nothing here widens what a run may do; it only answers, ahead of
time, questions the run would have asked.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .. import paths, plugin_api

# Only ordinary changes can be agreed ahead of time.
PLANNABLE = frozenset({"write", "shell"})
MAX_ITEMS = 60
MAX_TARGET = 500

# Tool names that are covered by a plan item of the given kind.
COVERED_TOOLS = {
    "write": frozenset(
        {
            "fs_write",
            "fs_patch",
            "fs_edit",
            "fs_multi_edit",
        }
    ),
    "shell": frozenset({"shell_run", "test_run"}),
}

INSTRUCTION = (
    "This is a plan run: change nothing. End your answer with every approval the build will "
    "need, in one block, one per line, exactly as the build will ask for it:\n"
    "```approvals\n"
    "write: path/relative/to/the/project.ext\n"
    "shell: the exact command you will run\n"
    "```\n"
    "List each file you will create or change and each command you will run, word for word. "
    "The owner approves this list once; anything you leave off, or write differently, will "
    "stop and ask during the build."
)

_BLOCK = re.compile(r"```approvals[^\n]*\n(.*?)```", re.S | re.I)
_LINE = re.compile(r"^\s*[-*]?\s*(write|shell)\s*:\s*(.+?)\s*$", re.I)


class PlanError(ValueError):
    pass


def _clean_target(kind: str, target: str) -> str:
    target = target.strip().strip("`").strip()
    if kind == "write":
        while target.startswith("./"):
            target = target[2:]
    return target


def parse(text: str) -> list[dict[str, str]]:
    """The approvals a plan's final answer lists, in order, without repeats."""
    items: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for block in _BLOCK.findall(str(text or "")):
        for line in block.splitlines():
            match = _LINE.match(line)
            if not match:
                continue
            kind = match.group(1).lower()
            target = _clean_target(kind, match.group(2))
            if not target or len(target) > MAX_TARGET or (kind, target) in seen:
                continue
            seen.add((kind, target))
            items.append({"kind": kind, "target": target})
            if len(items) >= MAX_ITEMS:
                return items
    return items


def _path(run_id: str, home: str | Path | None = None) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id or ""):
        raise PlanError("that plan is not one Faraday knows")
    return paths.subdir("state", home) / "planned" / f"{run_id}.json"


def save(
    run_id: str, workspace: str, items: list[dict[str, str]], home: str | Path | None = None
) -> None:
    path = _path(run_id, home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"workspace": workspace, "items": items}), encoding="utf-8")


def load(run_id: str, home: str | Path | None = None) -> dict[str, Any]:
    try:
        payload = json.loads(_path(run_id, home).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PlanError("that plan is not one Faraday knows") from exc
    return payload if isinstance(payload, dict) else {}


def agreed(
    run_id: str, workspace: str, wanted: Any, home: str | Path | None = None
) -> frozenset[tuple[str, str]]:
    """The owner's ticked items, each checked against what the plan really listed."""
    record = load(run_id, home)
    if str(record.get("workspace") or "") != str(workspace):
        raise PlanError("that plan was made for another project")
    proposed = {
        (str(row.get("kind")), str(row.get("target")))
        for row in record.get("items") or []
        if isinstance(row, dict)
    }
    if not isinstance(wanted, list):
        raise PlanError("choose the approvals to give")
    chosen: set[tuple[str, str]] = set()
    for row in wanted:
        if not isinstance(row, dict):
            raise PlanError("each approval needs a kind and a target")
        key = (str(row.get("kind") or ""), str(row.get("target") or ""))
        if key not in proposed:
            raise PlanError("an approval was not in the plan; make a new plan to ask for it")
        chosen.add(key)
    return frozenset(chosen)


def covered_tools(kind: str) -> frozenset[str]:
    """Tool names covered by a plan item of *kind*: the core table plus any plugin tool that asked."""
    names = set(COVERED_TOOLS.get(kind, frozenset()))
    for entry in plugin_api.active().tools.values():
        if entry.plan_cover and entry.kind == kind:
            names.add(entry.name)
    return frozenset(names)


def covers(agreed_items: frozenset[tuple[str, str]], kind: str, target: str, *, network: bool, tool: str) -> bool:
    """True when this exact request was approved with the plan."""
    if network or kind not in PLANNABLE or tool not in covered_tools(kind):
        return False
    entry = plugin_api.active().tools.get(tool)
    if entry is not None and entry.multi_target:
        return all((kind, part) in agreed_items for part in target.split(", "))
    return (kind, target) in agreed_items

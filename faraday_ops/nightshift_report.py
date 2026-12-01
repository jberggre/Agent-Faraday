"""The morning handoff for the night shift.

Read-only: it lists finished branches waiting for the owner's approval and splits
the open blockers into the ones only the owner can clear and the ones Faraday can
retry. It never lands a branch, never edits one and never clears a blocker.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_OWNER_WORDS = re.compile(
    r"\b(allow|permission|log ?in|credential|terms|token|api key|owner must|owner's call)\b",
    re.IGNORECASE,
)
MAX_BRANCHES = 12
MAX_SUBJECTS = 8


@dataclass(frozen=True)
class Branch:
    name: str
    subjects: list[str]
    files: int


def _git(repo: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def finished_branches(repo: Path, base: str = "main") -> list[Branch]:
    """Local branches with commits that *base* does not have, newest work first."""
    refs = _git(repo, "for-each-ref", "--sort=-committerdate", "--format=%(refname:short)", "refs/heads")
    if refs is None or _git(repo, "rev-parse", "--verify", "-q", base) is None:
        return []
    found: list[Branch] = []
    for name in refs.split():
        if name == base:
            continue
        log = _git(repo, "log", "--format=%s", f"{base}..{name}")
        if not log or not log.strip():
            continue
        names = _git(repo, "diff", "--name-only", f"{base}...{name}") or ""
        subjects = log.strip().splitlines()
        found.append(Branch(name, subjects[:MAX_SUBJECTS], len([n for n in names.splitlines() if n])))
        if len(found) >= MAX_BRANCHES:
            break
    return found


def classify(items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(needs the owner, Faraday can retry)."""
    owner: list[dict[str, Any]] = []
    retry: list[dict[str, Any]] = []
    for item in items:
        text = f"{item.get('title', '')} {item.get('detail', '')}"
        if item.get("kind", "blocker") != "blocker" or _OWNER_WORDS.search(text):  # a non-blocker item is a decision for the owner
            owner.append(item)
        else:
            retry.append(item)
    return owner, retry


def render(branches: list[Branch], owner: list[dict[str, Any]], retry: list[dict[str, Any]]) -> str:
    lines = ["# Night shift handoff", ""]
    lines.append("## Finished work waiting for your approval")
    if not branches:
        lines.append("Nothing finished and waiting.")
    for b in branches:
        lines.append(f"- `{b.name}`: {len(b.subjects)} commit(s), {b.files} file(s). "
                     f"Look with `git diff main...{b.name}`.")
        lines.extend(f"    - {s}" for s in b.subjects)
    lines.append("")
    lines.append("Nothing above was applied to main; it stays on its branch until you approve it.")
    lines.append("")
    lines.append("## Needs you")
    lines.extend(f"- {i.get('title', '?')}: {str(i.get('detail', '')).splitlines()[0][:200]}"
                 for i in owner) if owner else lines.append("Nothing.")
    lines.append("")
    lines.append("## Faraday can retry")
    lines.extend(f"- {i.get('title', '?')}: {str(i.get('detail', '')).splitlines()[0][:200]}"
                 for i in retry) if retry else lines.append("Nothing.")
    return "\n".join(lines) + "\n"

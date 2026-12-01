"""Keep going until a command the owner typed passes: the command decides, not the model's word.

It runs in the run's own sandbox without the network, a bounded number of times, and inside the run's own
step, time and GPU limits. Tests and test settings that were there at the start are watched: when one has
changed, the report says so, because a check can also be passed by changing the check.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..improve.checks import JUDGES
from . import tools as tools_mod

ROUNDS = 6  # times the command is run, the first included
CHECK_S = 600.0
MAX_COMMAND = 500
TAIL = 4000
MAX_WATCHED = 2000
_SKIP = {*tools_mod.SEARCH_SKIP, ".worktrees"}


def _watched(root: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for folder, names, files in os.walk(root):
        names[:] = sorted(name for name in names if name not in _SKIP)
        for name in sorted(files):
            path = Path(folder) / name
            relative = path.relative_to(root).as_posix()
            if not any(fnmatch.fnmatchcase(relative.casefold(), pattern.casefold()) for pattern in JUDGES):
                continue
            if len(found) >= MAX_WATCHED:
                return found
            try:
                found[relative] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
            except OSError:
                found[relative] = ""
    return found


def _steady(text: str) -> str:
    """The output without what differs every time: durations, addresses, temporary folders."""
    return re.sub(r"0x[0-9a-f]+|\d+(?:\.\d+)?\s?m?s\b|/tmp/\S+", "", text)


@dataclass
class Check:
    command: str
    root: Path
    round: int = 0
    last: str = ""
    same: int = 0
    before: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.before = _watched(self.root)

    def run(self, ctx: Any, remaining_s: float) -> dict[str, Any]:
        self.round += 1
        limit = max(1.0, min(CHECK_S, remaining_s))
        done = tools_mod._run_argv(replace(ctx, timeout_s=limit), ["bash", "-c", self.command])
        tail = f"{done.output or ''}\n{done.error or ''}".strip()[-TAIL:]
        steady = _steady(tail)
        self.same = self.same + 1 if not done.ok and steady == self.last else 0
        self.last = steady
        return {"command": self.command, "round": self.round, "ok": bool(done.ok), "exit": done.exit_code, "tail": tail}

    def gives_up(self) -> str:
        if self.same >= 2:
            return f"`{self.command}` failed the same way three times"
        if self.round >= ROUNDS:
            return f"`{self.command}` still fails after {self.round} tries"
        return ""

    def ask(self, outcome: dict[str, Any]) -> str:
        return (
            f"The check `{self.command}` failed (try {self.round} of {ROUNDS}, exit status {outcome['exit']}). Its "
            f"output:\n\n{outcome['tail'] or '(no output)'}\n\nFind the cause and fix it, then answer again; the check "
            "will be run again. Do not change existing tests, test settings or the check itself to make it pass. If "
            "it cannot be fixed here, say exactly what is in the way."
        )

    def passed(self) -> str:
        """A line for the report, with what the owner should look at."""
        note = f"\n\nChecked: `{self.command}` passed (try {self.round})."
        now = _watched(self.root)
        changed = sorted(name for name, digest in self.before.items() if now.get(name) != digest)
        if changed:
            shown = ", ".join(f"`{name}`" for name in changed[:5]) + (" and more" if len(changed) > 5 else "")
            note += f" Tests or test settings that were already there changed during this run, so look at them: {shown}."
        return note

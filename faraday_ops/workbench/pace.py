"""Is this run short of time, or changing the same thing and failing again? A word to the model, once each.

Measured 2026-12-01: a run rewrote one file twelve times by trial and error, had its tests passing after
507 s and was cut off at 560 s before the owner's check had ever been run.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

WARN_AT = 0.7  # share of the time gone when the model is told
RESERVE = 0.15  # share of the time kept for the owner's check
RESERVE_MAX_S = 120.0
SLIVER = 60  # lines: fewer is a sliver of a file
SLIVERS = 5
CYCLES = 3  # changed it, ran it, it failed
RUN_TOOLS = frozenset({"shell_run", "test_run"})
WRITE_TOOLS = frozenset({"fs_write", "fs_edit", "fs_patch", "fs_multi_edit"})


def _long(seconds: float) -> str:
    return f"{max(1, round(seconds / 60))} min" if seconds >= 90 else f"{max(1, round(seconds))} s"


@dataclass
class Pace:
    limit_s: float
    warned: bool = False
    checked_early: bool = False
    changed: bool = False  # anything written since the run began
    unproved: bool = False  # written since the last command
    cycles: int = 0
    told: int = 0
    slivers: dict[str, int] = field(default_factory=dict)

    def read_note(self, name: str, arguments: Any) -> str:
        """Once per file: each tiny read is a whole model call (measured: 22 reads of 10 to 30 lines of one file)."""
        if name != "fs_read" or not isinstance(arguments, dict):
            return ""
        path, limit = str(arguments.get("path") or ""), arguments.get("limit")
        if not path or isinstance(limit, bool) or not isinstance(limit, int) or limit >= SLIVER:
            return ""
        self.slivers[path] = self.slivers.get(path, 0) + 1
        if self.slivers[path] != SLIVERS:
            return ""
        return f"\n[you have read {path[:120]} in small pieces {SLIVERS} times; read 300 lines at a time instead.]"

    def time_note(self, gone_s: float) -> str:
        left = self.limit_s - gone_s
        if self.warned or left <= 0 or gone_s < self.limit_s * WARN_AT:
            return ""
        self.warned = True
        return (
            f"\n[time: about {_long(left)} left of {_long(self.limit_s)}. Run the tests now, then finish or report what "
            "remains. Start nothing new.]"
        )

    def check_now(self, gone_s: float) -> bool:
        """Time for the owner's check, while there is still time to run it."""
        if self.checked_early or not self.changed:
            return False
        left = self.limit_s - gone_s
        if left > min(RESERVE_MAX_S, self.limit_s * RESERVE):
            return False
        self.checked_early = True
        return True

    def saw(self, name: str, ok: bool, exit_code: int | None) -> None:
        if name in WRITE_TOOLS:
            if ok:
                self.changed = self.unproved = True
        elif name == "delegate":
            self.changed = True
            self.cycles = 0
        elif name in RUN_TOOLS and self.unproved:
            if exit_code == 0 or ok:
                self.cycles, self.unproved = 0, False
            elif exit_code is not None:
                self.cycles, self.unproved = self.cycles + 1, False

    def stuck_note(self, tools: Iterable[str]) -> str:
        if self.cycles < CYCLES or self.told >= 2:
            return ""
        times, self.cycles = self.cycles, 0
        self.told += 1
        ask = (
            " If no one cause fits, ask for a second opinion with `delegate` (need=[], task=\"review\"): paste the "
            "failing output and the code it points to."
            if "delegate" in tools else ""
        )
        return (
            f"You have changed the code and run it {times} times and it still fails. Stop editing. Say in two "
            "sentences what each attempt showed and what one cause explains all of them. Test that cause with one "
            "small command before you change anything else, then fix the cause, not the symptom." + ask
        )


# Measured 2026-12-01: asked for something its limits made impossible, a model wrote 63,000 characters of
# "Hmm", "Actually", "Wait" in one answer, for ten minutes, and did nothing.
RAMBLE_MARKS = 12
RAMBLE_CHARS = 4000
RAMBLE_STOPS = 2  # answers cut short in one run
_MARK = re.compile(
    r"(?im)(?:^|[.!?]\s+)(?:wait\b|hmm\b|actually\b|but wait\b|no, (?:that|wait)|let me (?:re-?\w+|think|just)\b|maybe\b)"
)
RAMBLE_ASK = (
    "Stop: you are going back and forth and nothing has been done for a long time. Choose one now. Either make one tool "
    "call that tests your best idea, or, if the task cannot be done as asked (a test asks for something another "
    "rule forbids, or the cause is in a file you may not change), answer: say exactly what contradicts what, where, and "
    "what you would change. Do not work around it."
)


class Rambling(Exception):
    """The answer under way was cut short; `text` is what had been written."""

    def __init__(self, text: str) -> None:
        super().__init__("the answer went back and forth")
        self.text = text


class Ramble:
    """Watches one answer as it is written."""

    def __init__(self) -> None:
        self.text = ""
        self._looked = 0
        self.tripped = False

    def feed(self, visible: str) -> None:
        self.text += visible
        if self.tripped or len(self.text) < RAMBLE_CHARS or len(self.text) - self._looked < 500:
            return
        self._looked = len(self.text)
        self.tripped = len(_MARK.findall(re.sub(r"```.*?(?:```|\Z)", " ", self.text, flags=re.S))) >= RAMBLE_MARKS

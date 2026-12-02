"""What a failed helper run says about the helper's account and about the files it left behind."""

from __future__ import annotations

import contextlib
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

FREE_REST_S = 3_600.0  # a free allowance comes back without a date: look again in an hour
OUT_REST_S = 43_200.0  # an empty account will not be back in minutes: look again in half a day
HINT_MAX_S = 3_600.0  # a wait read from anything less certain never benches a helper for longer
TAIL_LINES = 6
SHORT_STDOUT = 400
SHOWN_FILES = 8
MAX_FILES = 2_000
GIT_TIMEOUT_S = 10.0

_OUT_RE = re.compile(
    r"credits? balance is too low"
    r"|exceeded your (?:monthly|weekly|current) (?:quota|limit)"
    r"|monthly (?:quota|limit) (?:exceeded|reached)"
    r"|\bout of credits\b"
    r"|^timestamp=\S+ level=ERROR .*free usage limit reached"
    r"|\"status\"\s*:\s*\"RESOURCE_EXHAUSTED\".*\"retryable\"\s*:\s*false",
    re.IGNORECASE,
)


def out_of_quota_line(result: dict[str, Any]) -> str | None:
    """The helper's own last words saying its account is empty, or None.

    Only the end of stderr is read, or a stdout so short it can be nothing but the error: a reply
    that discusses quotas proves nothing about the account.
    """
    if result.get("ok") or result.get("timed_out") or result.get("cancelled"):
        return None
    if result.get("exit_code") in (None, 0):
        return None
    lines = str(result.get("stderr") or "").strip().splitlines()[-TAIL_LINES:]
    stdout = str(result.get("stdout") or "").strip()
    if len(stdout) <= SHORT_STDOUT and not lines:
        lines = stdout.splitlines()[-TAIL_LINES:]
    if _soon(str(result.get("stderr") or "") + "\n" + stdout):
        return None  # a limit per minute, or one the provider says lifts shortly: a wait, not an empty account
    for line in lines:
        if not _OUT_RE.search(line):
            continue
        quoted = re.search(r'error\.error="([^"]+)', line)
        if quoted:
            return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", quoted[1]).strip()[:120]
        if "{" in line:
            return "its account is used up"
        said = re.sub(r"^\s*error:\s*", "", line, flags=re.IGNORECASE)
        said = re.sub(r"\s*\(Request ID:[^)]*\)\s*$", "", said, flags=re.IGNORECASE)
        return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", said).strip()[:120]
    return None


_PER_SHORT = re.compile(r"\bper (?:minute|second)\b|\brequests? per min", re.IGNORECASE)
_RETRY_S = re.compile(r"retry (?:in|after)\s+(\d+(?:\.\d+)?)\s*s", re.IGNORECASE)
_RETRY_MS = re.compile(r"retryDelayMs[\"']?\s*[:=]\s*(\d+)", re.IGNORECASE)


def _soon(text: str) -> bool:
    """Does the provider say this lifts within the hour? Measured 2026-12-01: Gemini's 5-a-minute limit says
    "You exceeded your current quota" too, with "retry in 38s"."""
    tail = text[-8_000:]
    if _PER_SHORT.search(tail):
        return True
    waits = [float(m) for m in _RETRY_S.findall(tail)] + [float(m) / 1000 for m in _RETRY_MS.findall(tail)]
    return bool(waits) and max(waits) < HINT_MAX_S


def rest_s(said: str) -> float:
    """How long to leave a helper that said this alone."""
    return FREE_REST_S if "free usage limit" in said.lower() else OUT_REST_S


def rest_words(entry: dict[str, Any], now: datetime | None = None) -> str:
    """How to say a helper is resting: why, and when it is back."""
    seconds = int(entry.get("cooldown_s") or 0)
    if seconds <= 0:
        return ""
    if not entry.get("out_of_quota"):
        return f"cooldown {seconds}s after a rate limit"
    current = (now or datetime.now().astimezone()).astimezone()
    back = current + timedelta(seconds=seconds)
    at = back.strftime("%H:%M" if back.date() == current.date() else "%a %H:%M")
    return f"out of quota, resting until {at}"


class Tree:
    """The state of a git work tree before a helper that may write starts in it."""

    def __init__(self, cwd: Path) -> None:
        self.cwd = Path(cwd)
        self.top: Path | None = None
        self.head = ""
        self.marks: dict[str, tuple[int, int] | None] = {}
        with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
            self.top = self._top()
            if self.top is not None:
                self.head = self._head()
                self.marks = self._dirty()

    def _git(self, *args: str) -> str:
        from .workbench import gitsafe

        argv = ["git", *gitsafe.SAFE_OPTIONS, "-C", str(self.cwd), *args]
        done = gitsafe.run(argv, self.cwd, timeout=GIT_TIMEOUT_S)
        return done.stdout if done.returncode == 0 else ""

    def _top(self) -> Path | None:
        said = self._git("rev-parse", "--show-toplevel").strip()
        return Path(said) if said else None

    def _head(self) -> str:
        return self._git("rev-parse", "--verify", "-q", "HEAD").strip()

    def _dirty(self) -> dict[str, tuple[int, int] | None]:
        out = self._git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
        marks: dict[str, tuple[int, int] | None] = {}
        for record in out.split("\0")[:MAX_FILES]:
            if len(record) < 4:
                continue
            name = record[3:]
            try:
                info = (self.top / name).lstat() if self.top else None
                marks[name] = (info.st_mtime_ns, info.st_size) if info else None
            except OSError:
                marks[name] = None
        return marks

    def changed(self) -> list[str] | None:
        """Files that differ from when this was taken; None when that cannot be told."""
        if self.top is None:
            return None
        try:
            now = self._dirty()
            names = {n for n in set(now) | set(self.marks) if now.get(n, 0) != self.marks.get(n, 0)}
            head = self._head()
            if head and self.head and head != self.head:
                committed = self._git("diff", "--name-only", "-z", "--no-renames", self.head, head)
                names.update(n for n in committed.split("\0") if n)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        return sorted(names)


def left_words(names: list[str], *, lead: str = "It stopped part way and ") -> str:
    """`It stopped part way and left changes in: …`, with names that cannot break a line."""
    if not names:
        return ""
    shown = [re.sub(r"[^\x20-\x7e]", "?", name)[:120] for name in names[:SHOWN_FILES]]
    more = f" and {len(names) - SHOWN_FILES} more" if len(names) > SHOWN_FILES else ""
    return f"{lead}left changes in: {', '.join(shown)}{more}"

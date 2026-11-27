"""The HUD's mood, derived from what the console is already doing.

The eye is decoration: it says what the turn is doing and is never the authority
on what the turn may do. This module is the one small state machine between the
signals the console already receives - a submitted line, the command's policy
kind, streamed chunks, a finished turn - and the moods both faces know.

It touches neither Textual nor the terminal, so the whole sequence can be driven
with a fake clock in a test:

    watch = MoodWatch(idle_after=0.2, clock=clock)
    watch.begin_turn()      # thinking
    watch.begin_command("write")  # coding
    watch.stream()          # speaking
    watch.settle()          # listening, waiting on the user
    watch.tick()            # sleeping once the quiet window has passed
    watch.touch()           # listening again on the next input

A manual selection (`/mood sleeping`) is held until the next real activity
clears it; nothing automatic overrides a pinned face.
"""
from __future__ import annotations

import time
from collections.abc import Callable

# Long enough that a quick answer does not put the eye to sleep, short enough
# that an idle session visibly rests. `harness.idle_sleep_s` overrides it.
DEFAULT_IDLE_AFTER_S = 180.0
# How long an alert face stays up after a failed turn before the eye relaxes.
DEFAULT_ALERT_S = 4.0

NAMES = (
    "idle",
    "listening",
    "thinking",
    "coding",
    "speaking",
    "verifying_code",
    "print_complete",
    "sleeping",
    "thermal_alert",
)
# Only a face that is waiting for the user may drift off to sleep; a turn that is
# still running is not idle however long it takes.
DRIFTS_OFF = ("listening", "idle", "print_complete")


class MoodWatch:
    """One session's expression. Deterministic given a clock."""

    def __init__(
        self,
        *,
        idle_after: float = DEFAULT_IDLE_AFTER_S,
        alert_for: float = DEFAULT_ALERT_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if idle_after <= 0:
            raise ValueError("idle_after must be positive")
        self.idle_after = float(idle_after)
        self.alert_for = float(alert_for)
        self._clock = clock
        self._now = clock()
        self._last_activity = self._now
        self._alert_until = 0.0
        self.manual = ""
        self.state = "listening"

    @property
    def mood(self) -> str:
        return self.state

    def _time(self, now: float | None) -> float:
        return self._clock() if now is None else float(now)

    def _active(self, now: float | None) -> float:
        """Mark activity: clear a manual pin and wake a sleeping eye."""
        self._now = self._time(now)
        self._last_activity = self._now
        self._alert_until = 0.0
        self.manual = ""
        return self._now

    def touch(self, now: float | None = None) -> str:
        """Input arrived. Listening again, awake."""
        self._active(now)
        if self.state in ("sleeping", "idle", "print_complete"):
            self.state = "listening"
        return self.state

    def begin_turn(self, now: float | None = None) -> str:
        """A delegated turn is starting up: the eye narrows and looks inward."""
        self._active(now)
        self.state = "thinking"
        return self.state

    def begin_command(self, kind: str | None, now: float | None = None) -> str:
        """A command is about to run. A write or a shell command is coding.

        Reads (`/status`, `/diff`, `/cost`) are not work on the workspace, so the
        eye simply stays listening.
        """
        self._active(now)
        self.state = "coding" if kind in ("write", "shell") else "listening"
        return self.state

    def stream(self, now: float | None = None) -> str:
        """Answer text is arriving: speaking."""
        self._active(now)
        self.state = "speaking"
        return self.state

    def settle(self, now: float | None = None) -> str:
        """The turn finished; the eye waits on the user."""
        self._now = self._time(now)
        self._last_activity = self._now
        if self.state != "thermal_alert":
            self.state = "listening"
        return self.state

    def alert(self, now: float | None = None) -> str:
        """A turn failed: hold the alert face for a moment, then relax."""
        self._now = self._time(now)
        self._last_activity = self._now
        self.state = "thermal_alert"
        self._alert_until = self._now + self.alert_for
        return self.state

    def select(self, name: str, now: float | None = None) -> str:
        """Pin a face by hand. The next real activity releases it."""
        key = str(name).strip().lower()
        if key not in NAMES:
            raise KeyError(f"unknown mood {name!r}; choose from {', '.join(NAMES)}")
        self._now = self._time(now)
        self.manual = key
        self.state = key
        return self.state

    def tick(self, now: float | None = None) -> str:
        """Advance the clock: relax an alert, or fall asleep when it is quiet."""
        self._now = self._time(now)
        if self.manual:
            return self.state
        if self.state == "thermal_alert":
            if self._now >= self._alert_until:
                self.state = "listening"
            return self.state
        if (
            self.state in DRIFTS_OFF
            and self._now - self._last_activity >= self.idle_after
        ):
            self.state = "sleeping"
        return self.state

    def wake_for(self, seconds: float) -> None:
        """Test/console helper: pretend the last activity was `seconds` ago."""
        self._last_activity = self._now - max(0.0, float(seconds))

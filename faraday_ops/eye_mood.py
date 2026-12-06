"""One mood for the eye, merged from every source that reports one.

The console, workbench runs and the daemon each know something about what
Faraday is doing. Each reports its own mood here; the eye shows the most urgent
fresh one. A source that goes quiet for `STALE_S` is ignored, so a crashed
daemon never pins a face, and `pleased` / `concerned` fall back to `idle` by
themselves.

Pure Python with an injectable clock, so tests drive it with a fake one.
Single-threaded: the eye polls the board from one thread, so there is no lock.
"""
from __future__ import annotations

import time
from collections.abc import Callable

from .persona_names import canonical_persona

# Most urgent first. `sleeping` is last, so it shows only when nothing else is
# fresh and every fresh source is asleep.
PRIORITY: tuple[str, ...] = (
    "alert",
    "concerned",
    "speaking",
    "working",
    "thinking",
    "listening",
    "pleased",
    "idle",
    "sleeping",
)
STALE_S = 30.0
TRANSIENT_S = {"pleased": 4.0, "concerned": 8.0}

# Names `faraday_ops.mood.MoodWatch` still emits.
LEGACY = {
    "coding": "working",
    "verifying_code": "working",
    "print_complete": "pleased",
    "thermal_alert": "alert",
}


PERSONAS = ("nebula", "sparky", "vesper", "helix")
MODES = (*PERSONAS, "bare")


class MoodBoard:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._sources: dict[str, tuple[str, float]] = {}
        self._persona = ""

    def set_persona(self, name: object) -> None:
        """The face or backdrop mode the console asked for; anything unknown is ignored."""
        name = canonical_persona(name)
        if isinstance(name, str) and name in MODES:
            self._persona = name

    def persona(self) -> str:
        return self._persona

    def report(self, source: str, mood: str, at: float | None = None) -> None:
        mood = LEGACY.get(mood, mood)
        if mood not in PRIORITY:
            return
        self._sources[source] = (mood, self._clock() if at is None else at)

    def sources(self) -> dict[str, tuple[str, float]]:
        return dict(self._sources)

    def current(self) -> str:
        now = self._clock()
        # Forget sources past STALE_S so per-run names (`run:<id>`) cannot pile up.
        for name in [n for n, (_, at) in self._sources.items() if now - at > STALE_S]:
            del self._sources[name]
        live: list[str] = []
        for mood, at in self._sources.values():
            age = now - at
            if age > TRANSIENT_S.get(mood, STALE_S):
                mood = "idle"
            live.append(mood)
        if not live:
            return "idle"
        return min(live, key=PRIORITY.index)

"""Fire-and-forget mood reports for the eye.

`state.publish` opens a socket, which a worker thread must not wait on. `report`
queues the mood and returns at once; one background daemon thread, started on
first use, sends it. A mood identical to the source's last reported one is not
queued again, and the queue is bounded. Nothing here raises.

The eye forgets a source that stays quiet for `eye_mood.STALE_S`, so every
held mood (`working` through a two-minute build, `sleeping` for as long as the
console sleeps) is re-sent every `HEARTBEAT_S`, and again at the next beat if
the send found no listener. The faces that end by themselves (`pleased`,
`concerned`, `alert`) go out once and are left to lapse on the board.

A mood that does not fit in a full queue is kept as that source's newest one
and sent once the queue has drained, so a dropped report never leaves the
heartbeat re-sending the mood it replaced.
"""
from __future__ import annotations

import contextlib
import queue
import threading
import time

from . import state

HEARTBEAT_S = 10.0
ONGOING = frozenset({"thinking", "listening", "working", "speaking"})
# Everything that is not a face which ends on its own.
HELD = ONGOING | {"idle", "sleeping"}
_QUEUE_MAX = 64
# Per-run sources would otherwise pile up for the life of the process.
_LAST_LIMIT = 256

_queue: queue.Queue[tuple[str, str]] = queue.Queue(maxsize=_QUEUE_MAX)
_last: dict[str, str] = {}  # last mood queued per source (dedupe in report)
_pending: dict[str, str] = {}  # newest mood per source that found the queue full
_sent: dict[str, tuple[str, float, bool]] = {}  # mood, sent at, delivered (drain thread)
_lock = threading.Lock()
_beat_lock = threading.Lock()  # held while the drain thread beats
_thread: threading.Thread | None = None
_clock = time.monotonic
_auto_beat = True  # tests drive the beat by hand


def report(source: str, mood: str) -> None:
    """Queue one mood for `source`; never blocks and never raises."""
    global _thread
    try:
        with _lock:
            if _last.get(source) == mood:
                return
            if _thread is None or not _thread.is_alive():
                _thread = threading.Thread(target=_drain, name="faraday-eye-publish", daemon=True)
                _thread.start()
            try:
                _queue.put_nowait((source, mood))
            except queue.Full:
                # The eye is far behind. Keep only the newest mood per source;
                # it goes out once the queue has drained.
                if source not in _pending and len(_pending) >= _LAST_LIMIT:
                    return
                _pending[source] = mood
            else:
                _pending.pop(source, None)  # a newer queued mood supersedes it
            if len(_last) >= _LAST_LIMIT:
                _last.clear()
            _last[source] = mood
    except Exception:  # noqa: BLE001 - a mood report must never disturb its caller
        return


def flush() -> None:
    """Wait until everything queued so far has been handled (for tests)."""
    _queue.join()


def reset() -> None:
    """Forget every source (for tests). Waits out a beat in progress."""
    with _beat_lock, _lock:
        _last.clear()
        _pending.clear()
        _sent.clear()


def _drain() -> None:
    while True:
        try:
            item = _queue.get(timeout=min(1.0, HEARTBEAT_S))
        except queue.Empty:
            if _auto_beat:
                with _beat_lock, contextlib.suppress(Exception):
                    heartbeat()
            continue
        try:
            with contextlib.suppress(Exception):  # the thread must outlive any one failure
                _send(*item)
        finally:
            _queue.task_done()


def _send(source: str, mood: str) -> None:
    if source not in _sent and len(_sent) >= _LAST_LIMIT:
        # Drop what no beat needs; a held source must keep its beat.
        for name in [n for n, (m, _at, _ok) in _sent.items() if m not in HELD]:
            del _sent[name]
        if len(_sent) >= _LAST_LIMIT:
            _sent.clear()
    _sent[source] = (mood, _clock(), bool(state.publish(mood, source=source)))


def heartbeat() -> None:
    """Send moods a full queue held back, then re-send each held mood that is
    due. One that never reached an eye waits for the same beat: with no eye
    listening, a retry every drain wake-up is a file read and a failed
    connect every second for the life of the console."""
    with _lock:
        held_back = dict(_pending)
        _pending.clear()
    for source, mood in held_back.items():
        _send(source, mood)
    now = _clock()
    for source, (mood, at, _delivered) in list(_sent.items()):
        if mood in HELD and now - at >= HEARTBEAT_S:
            _send(source, mood)

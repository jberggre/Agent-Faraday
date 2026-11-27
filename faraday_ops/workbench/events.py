"""Persisted, ordered run events with bounded in-process fan-out."""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
import time
from collections.abc import Iterator
from typing import Any

from .store import StoreError, WorkbenchStore, _now

# A subscription asked for heartbeats yields {"kind": HEARTBEAT_KIND} after
# this long without an event, so a stream writer can send an SSE comment and a
# client's read timeout does not end the stream during an approval wait.
HEARTBEAT_KIND = "stream.keepalive"
DELTA_KIND = "run.delta"
# Model text is coalesced into one event per ~1 KB or 250 ms, not one per chunk.
DELTA_FLUSH_BYTES = 1024
DELTA_FLUSH_S = 0.25
PRUNE_EVERY = 200


class EventBus:
    """Persist first, fan out second; a slow reader loses old events, never blocks."""

    def __init__(
        self,
        store: WorkbenchStore,
        *,
        queue_size: int = 64,
        max_events_per_run: int = 10_000,
    ) -> None:
        self.store = store
        self.queue_size = max(1, int(queue_size))
        self.max_events_per_run = max(1, int(max_events_per_run))
        self._queues: dict[int, tuple[str, queue.Queue[dict[str, Any] | None]]] = {}
        self._lock = threading.Lock()
        self.dropped = 0
        # Retention is enforced every `prune_every` inserts per run, so a run
        # holds at most max_events_per_run + prune_every rows.
        self.prune_every = max(1, min(PRUNE_EVERY, self.max_events_per_run // 10))
        self._inserts: dict[str, int] = {}
        self._pending: dict[str, tuple[list[str], float]] = {}
        self._pending_lock = threading.Lock()

    def publish_delta(self, run_id: str, text: str) -> None:
        """Buffer model text; publish it as one `run.delta` per ~1 KB or 250 ms.

        Any other event for the run flushes the buffer first, so order holds.
        """
        if not text:
            return
        with self._pending_lock:
            parts, since = self._pending.get(run_id, ([], time.monotonic()))
            parts.append(text)
            self._pending[run_id] = (parts, since)
            due = (
                sum(len(part) for part in parts) >= DELTA_FLUSH_BYTES
                or time.monotonic() - since >= DELTA_FLUSH_S
            )
        if due:
            self.flush(run_id)

    def flush(self, run_id: str) -> None:
        """Publish any buffered model text for `run_id` now."""
        with self._pending_lock:
            pending = self._pending.pop(run_id, None)
        if pending and pending[0]:
            self._publish(run_id, DELTA_KIND, {"text": "".join(pending[0])})

    def publish(self, run_id: str, kind: str, data: Any) -> dict[str, Any]:
        if kind != DELTA_KIND:
            self.flush(run_id)
        return self._publish(run_id, kind, data)

    def _prune(self, connection: sqlite3.Connection, run_id: str) -> None:
        """Trim a run to its cap, dropping model text before any evidence."""
        count = int(
            connection.execute(
                "SELECT COUNT(*) FROM run_events WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
        )
        excess = count - self.max_events_per_run
        if excess <= 0:
            return
        removed = connection.execute(
            "DELETE FROM run_events WHERE id IN (SELECT id FROM run_events WHERE run_id = ? AND kind = ? ORDER BY seq LIMIT ?)",
            (run_id, DELTA_KIND, excess),
        ).rowcount
        excess -= max(0, int(removed or 0))
        if excess > 0:
            connection.execute(
                "DELETE FROM run_events WHERE id IN (SELECT id FROM run_events WHERE run_id = ? ORDER BY seq LIMIT ?)",
                (run_id, excess),
            )

    def _publish(self, run_id: str, kind: str, data: Any) -> dict[str, Any]:
        connection = self.store.connection()
        try:
            with self.store.transaction():
                seq = int(
                    connection.execute(
                        "SELECT COALESCE(MAX(seq), 0) + 1 FROM run_events WHERE run_id = ?",
                        (run_id,),
                    ).fetchone()[0]
                )
                cursor = connection.execute(
                    "INSERT INTO run_events (run_id, seq, kind, data, created_at) VALUES (?, ?, ?, ?, ?)",
                    (run_id, seq, kind, json.dumps(data, default=str), _now()),
                )
                event_id = int(cursor.lastrowid or 0)
                with self._lock:
                    inserts = self._inserts.get(run_id, 0) + 1
                    self._inserts[run_id] = inserts
                if inserts % self.prune_every == 0:
                    self._prune(connection, run_id)
                row = connection.execute(
                    "SELECT * FROM run_events WHERE id = ?", (event_id,)
                ).fetchone()
        except sqlite3.IntegrityError as exc:
            raise StoreError(f"cannot publish event for run {run_id!r}: {exc}") from exc
        if row is None:  # pragma: no cover
            raise StoreError("published event disappeared")
        event = self._decode(dict(row))
        with self._lock:
            inboxes = list(self._queues.values())
        for subscribed_run, inbox in inboxes:
            if subscribed_run != run_id:
                continue
            try:
                inbox.put_nowait(event)
            except queue.Full:
                with self._lock:
                    self.dropped += 1
                try:
                    inbox.get_nowait()
                except queue.Empty:  # pragma: no cover
                    pass
                try:
                    inbox.put_nowait(event)
                except queue.Full:  # pragma: no cover
                    pass
        return event

    def since(self, run_id: str, seq: int = 0) -> list[dict[str, Any]]:
        rows = (
            self.store.connection()
            .execute(
                "SELECT * FROM run_events WHERE run_id = ? AND seq > ? ORDER BY seq",
                (run_id, int(seq)),
            )
            .fetchall()
        )
        return [self._decode(dict(row)) for row in rows]

    def subscribe(
        self, run_id: str, after: int = 0, *, heartbeat_s: float | None = None
    ) -> Iterator[dict[str, Any]]:
        """Replay persistence, then follow live events with de-duplication.

        With `heartbeat_s`, an idle subscription yields a heartbeat marker
        (`{"kind": HEARTBEAT_KIND}`) that is not a stored event.
        """
        inbox: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=self.queue_size)
        token = id(inbox)
        with self._lock:
            self._queues[token] = (run_id, inbox)
        last = int(after)
        try:
            for event in self.since(run_id, last):
                last = max(last, int(event["seq"]))
                yield event
            idle_since = time.monotonic()
            while True:
                try:
                    event = inbox.get(timeout=0.25 if heartbeat_s is None else min(0.25, heartbeat_s))
                except queue.Empty:
                    if heartbeat_s is not None and time.monotonic() - idle_since >= heartbeat_s:
                        idle_since = time.monotonic()
                        yield {"kind": HEARTBEAT_KIND}
                    continue
                if event is None:
                    return
                if int(event["seq"]) <= last:
                    continue
                last = int(event["seq"])
                idle_since = time.monotonic()
                yield event
        finally:
            with self._lock:
                self._queues.pop(token, None)

    @staticmethod
    def _decode(row: dict[str, Any]) -> dict[str, Any]:
        event = {
            "id": row.get("id"),
            "run_id": row.get("run_id"),
            "seq": int(row.get("seq") or 0),
            "kind": row.get("kind"),
            "created_at": row.get("created_at"),
        }
        try:
            event["data"] = json.loads(row.get("data") or "null")
        except (TypeError, ValueError) as exc:
            event["data"] = None
            event["error"] = f"corrupt event payload: {exc}"
        return event

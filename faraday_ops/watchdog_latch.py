"""One watchdog failure is one message, even across separate timer processes.

`supervise --once` is a new process every minute, so an in-memory dedupe window
cannot survive between ticks. This latch persists the last observed state. It
sends only on a healthy -> failing edge and on the failing -> healthy recovery,
and it does not mark a message delivered when the notifier only printed it.
"""
from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .notify import Notifier

try:  # POSIX target; the Windows test path has no fcntl and stays sequential.
    import fcntl
except ImportError:  # pragma: no cover - exercised only on non-POSIX hosts
    fcntl = None  # type: ignore[assignment]


@dataclass(frozen=True)
class LatchResult:
    changed: bool
    healthy: bool
    delivered: bool
    message: str
    path: str
    message_id: int | None = None


class WatchdogLatch:
    def __init__(self, path: str | os.PathLike[str], notifier: Notifier) -> None:
        self.path = Path(path).expanduser()
        self.notifier = notifier

    def _load(self) -> dict[str, Any]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _write(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        try:
            temporary.chmod(0o600)
        except OSError:
            pass
        os.replace(temporary, self.path)

    def _send(self, message: str) -> bool:
        try:
            self.notifier.send(message)
        except Exception as exc:  # noqa: BLE001 - delivery failure is reported, not raised
            print(f"[faraday] watchdog notification failed: {exc}", file=sys.stderr)
            return False
        return bool(getattr(self.notifier, "delivers", True))

    def _message_id(self) -> int | None:
        value = getattr(self.notifier, "last_message_id", None)
        return value if isinstance(value, int) else None

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Serialize the read/send/write edge across timer and manual runs."""
        lock_path = self.path.with_name(f"{self.path.name}.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle = lock_path.open("a", encoding="utf-8")
        try:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()

    def observe(
        self,
        healthy: bool,
        detail: str,
        *,
        now: datetime | None = None,
        condition: str = "",
    ) -> LatchResult:
        with self._locked():
            return self._observe(healthy, detail, now=now, condition=condition)

    def _observe(
        self,
        healthy: bool,
        detail: str,
        *,
        now: datetime | None,
        condition: str,
    ) -> LatchResult:
        moment = (now or datetime.now(UTC)).isoformat()
        previous = self._load()
        was_failing = bool(previous.get("failing"))
        if healthy:
            if not was_failing:
                self._write(
                    {
                        "failing": False,
                        "last_seen": moment,
                        "detail": detail,
                    }
                )
                return LatchResult(False, True, False, "", str(self.path))
            message = f"Faraday watchdog recovered — {detail}"
            delivered = self._send(message)
            if delivered:
                self._write(
                    {
                        "failing": False,
                        "last_seen": moment,
                        "recovered_at": moment,
                        "detail": detail,
                    }
                )
            return LatchResult(True, True, delivered, message, str(self.path), self._message_id())
        if was_failing:
            previous_condition = str(previous.get("condition") or "")
            if condition and previous_condition and condition != previous_condition:
                # A different fault class is a new condition, even while the
                # previous one is unresolved. This is still edge-triggered.
                message = f"Faraday watchdog alert — {detail}"
                delivered = self._send(message)
                if delivered:
                    self._write(
                        {
                            "failing": True,
                            "since": moment,
                            "last_seen": moment,
                            "detail": detail,
                            "condition": condition,
                        }
                    )
                return LatchResult(
                    True, False, delivered, message, str(self.path), self._message_id()
                )
            payload = {**previous, "last_seen": moment, "detail": detail}
            if condition:
                payload["condition"] = condition
            self._write(payload)
            return LatchResult(False, False, False, "", str(self.path))
        message = f"Faraday watchdog alert — {detail}"
        delivered = self._send(message)
        if delivered:
            self._write(
                {
                    "failing": True,
                    "since": moment,
                    "last_seen": moment,
                    "detail": detail,
                    **({} if not condition else {"condition": condition}),
                }
            )
        return LatchResult(
            True, False, delivered, message, str(self.path), self._message_id()
        )

    def observe_transient(
        self, detail: str, *, now: datetime | None = None
    ) -> LatchResult:
        """Record a first probe miss without creating an alert or a recovery."""
        moment = (now or datetime.now(UTC)).isoformat()
        with self._locked():
            previous = self._load()
            failing = bool(previous.get("failing"))
            payload = {
                **previous,
                "failing": failing,
                "last_seen": moment,
                "detail": detail,
            }
            self._write(payload)
            return LatchResult(False, not failing, False, "", str(self.path))

    def announce(self, message: str) -> LatchResult:
        """Send a non-edge notice (for example a successful restart)."""
        with self._locked():
            delivered = self._send(message)
            return LatchResult(
                True, True, delivered, message, str(self.path), self._message_id()
            )

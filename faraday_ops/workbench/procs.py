"""Background processes for one run: start, read what they printed, stop.

A dev server or a watcher cannot be a blocking `shell_run`. The table keeps at
most `MAX_PROCS` children, each in its own process group with a bounded output
ring buffer, and kills them all when the run ends.
"""
from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
from collections import deque
from collections.abc import Sequence
from pathlib import Path

MAX_PROCS = 4
RING_BYTES = 64 * 1024


class ProcError(RuntimeError):
    """A process request was refused; the message is safe to show the model."""


def stop_process_group(process: subprocess.Popen) -> None:
    """Stop the child's whole process group, not just the immediate process."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=1.0)


class _Proc:
    def __init__(self, process: subprocess.Popen) -> None:
        self.process = process
        self.buffer: deque[bytes] = deque()
        self.size = 0
        self.dropped = 0  # bytes discarded from the front, for absolute offsets
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._pump, daemon=True)
        self.reader.start()

    def _pump(self) -> None:
        stream = self.process.stdout
        if stream is None:
            return
        while True:
            chunk = stream.read1(4096) if hasattr(stream, "read1") else stream.read(4096)
            if not chunk:
                return
            with self.lock:
                self.buffer.append(chunk)
                self.size += len(chunk)
                while self.size > RING_BYTES and self.buffer:
                    old = self.buffer.popleft()
                    self.size -= len(old)
                    self.dropped += len(old)


class ProcessTable:
    def __init__(self) -> None:
        self._procs: dict[str, _Proc] = {}
        self._count = 0
        self._lock = threading.Lock()

    def start(self, argv: Sequence[str], cwd: Path, env: dict[str, str]) -> str:
        with self._lock:
            live = sum(1 for p in self._procs.values() if p.process.poll() is None)
            if live >= MAX_PROCS:
                raise ProcError(f"at most {MAX_PROCS} background processes; stop one first")
            try:
                process = subprocess.Popen(
                    list(argv),
                    cwd=cwd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    env=env,
                    start_new_session=True,
                )
            except (OSError, ValueError) as exc:
                raise ProcError(f"command failed to start: {exc}") from exc
            self._count += 1
            pid = f"p{self._count}"
            self._procs[pid] = _Proc(process)
            return pid

    def _get(self, pid: str) -> _Proc:
        proc = self._procs.get(pid)
        if proc is None:
            raise ProcError(f"unknown process {pid!r}")
        return proc

    def read(self, pid: str, since: int = 0) -> tuple[str, int, bool, int | None]:
        """(text from absolute offset `since`, next offset, truncated, exit code or None)."""
        proc = self._get(pid)
        with proc.lock:
            data = b"".join(proc.buffer)
            start = proc.dropped
        end = start + len(data)
        truncated = since < start
        offset = max(since, start)
        text = data[offset - start :].decode("utf-8", errors="replace")
        return text, end, truncated, proc.process.poll()

    def stop(self, pid: str) -> int | None:
        proc = self._get(pid)
        # Always signal the group: a shell that backgrounded a child has already
        # exited (poll() is set) while the child keeps the group and the pipe open.
        stop_process_group(proc.process)
        proc.reader.join(timeout=1.0)
        return proc.process.poll()

    def stop_all(self) -> None:
        for pid in list(self._procs):
            with contextlib.suppress(ProcError):
                self.stop(pid)

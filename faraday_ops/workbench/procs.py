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
import time
from collections import deque
from collections.abc import Callable, Sequence
from pathlib import Path

from faraday_ops import host_os

MAX_PROCS = 4
RING_BYTES = 64 * 1024


class ProcError(RuntimeError):
    """A process request was refused; the message is safe to show the model."""


def _descendants(root_pid: int) -> list[int]:
    """Every process below `root_pid` (children, grandchildren...), read from /proc or ps; [] where there is none.

    Taken before anything is signalled: a command that left the process group (the sandbox starts
    its command in a new session) is still a descendant, and once its parent dies it would be
    re-parented and impossible to find.
    """
    if not host_os.is_linux():
        rows = host_os.process_table()
        if not rows:
            return []
        parents: dict[int, list[int]] = {}
        for row in rows:
            pid = row.get("pid")
            ppid = row.get("ppid")
            if isinstance(pid, int) and isinstance(ppid, int):
                parents.setdefault(ppid, []).append(pid)
        found: list[int] = []
        queue = [root_pid]
        while queue:
            for child in parents.get(queue.pop(), []):
                if child not in found:
                    found.append(child)
                    queue.append(child)
        return found
    parents = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for name in entries:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as handle:
                fields = handle.read().rsplit(")", 1)[1].split()
            parents.setdefault(int(fields[1]), []).append(int(name))
        except (OSError, IndexError, ValueError):
            continue
    found: list[int] = []
    queue = [root_pid]
    while queue:
        for child in parents.get(queue.pop(), []):
            if child not in found:
                found.append(child)
                queue.append(child)
    return found


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if not host_os.is_linux():
        try:
            rows = host_os.process_table()
        except Exception:  # noqa: BLE001 - boundary: ps failed, assume alive
            return True
        if rows is None:  # ps failed or printed nothing, and os.kill just found the pid
            return True
        for row in rows:
            if row.get("pid") != pid:
                continue
            stat = str(row.get("stat", ""))
            return not stat.startswith("Z")
        return False
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"  # a zombie is already dead
    except (OSError, IndexError):
        return True


def _signal(process: subprocess.Popen, family: list[int], sig: int) -> None:
    """Signal the child's group, the child itself, and every known descendant; no refusal stops the rest."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, sig)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        process.send_signal(sig)
    for pid in family:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, sig)


def stop_process_group(process: subprocess.Popen) -> None:
    """Stop the child, its process group and everything it started, even what left the group."""
    family = _descendants(process.pid)
    _signal(process, family, signal.SIGTERM)
    try:
        process.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        _signal(process, family, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=1.0)
    # The parent is gone; give what it started a moment, then end whatever is left.
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and any(_alive(pid) for pid in family):
        time.sleep(0.02)
    for pid in family:
        if _alive(pid):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)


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


class BoundedCapture:
    """Reads a child's output on a thread and keeps only the first head_bytes and the last tail_bytes."""

    def __init__(self, stream, *, head_bytes: int = 1 << 20, tail_bytes: int = 1 << 20) -> None:
        self._stream = stream
        self._head_limit = head_bytes
        self._tail_limit = tail_bytes
        self._head = bytearray()
        self._tail: deque[bytes] = deque()
        self._tail_size = 0
        self._total = 0
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        stream = self._stream
        while True:
            chunk = stream.read1(65536) if hasattr(stream, 'read1') else stream.read(65536)
            if not chunk:
                return
            self._total += len(chunk)
            room = self._head_limit - len(self._head)
            if room > 0:
                self._head += chunk[:room]
                chunk = chunk[room:]
            if chunk:
                self._tail.append(chunk)
                self._tail_size += len(chunk)
                while self._tail_size - len(self._tail[0]) >= self._tail_limit:
                    self._tail_size -= len(self._tail.popleft())

    def wait(self, timeout: float) -> bool:
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def result(self) -> tuple[bytes, int]:
        tail = b''.join(self._tail)[-self._tail_limit:]
        data = bytes(self._head) + tail
        return data, self._total - len(data)


class ProcessTable:
    def __init__(self) -> None:
        self._procs: dict[str, _Proc] = {}
        self._count = 0
        self._ends: dict[str, Callable[[], None]] = {}
        self._lock = threading.Lock()

    def start(
        self, argv: Sequence[str], cwd: Path, env: dict[str, str], *, on_end: Callable[[], None] | None = None
    ) -> str:
        """`on_end` is called once the process has ended, and again when everything is stopped."""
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
            if on_end is not None:
                self._ends[pid] = on_end

                def ended() -> None:
                    process.wait()
                    with contextlib.suppress(Exception):
                        on_end()

                threading.Thread(target=ended, daemon=True, name=f"proc-end-{pid}").start()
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
        """Stop every process; one that will not stop does not keep the rest running."""
        for pid in list(self._procs):
            with contextlib.suppress(Exception):
                self.stop(pid)
        for on_end in list(self._ends.values()):
            with contextlib.suppress(Exception):
                on_end()

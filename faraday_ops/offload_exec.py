"""TTY pty runner and streaming batch runner for CLI offload providers."""

from __future__ import annotations

import contextlib
import os
import select
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .offload_config import OffloadError, Provider
from .offload_proc import (
    STDOUT_HEAD,
    _clean_tty,
    _complete_batch,
    _giving_up,
    _is_windows,
    _kill,
    _pump_fd,
    _set_winsize,
    _truncate,
    _tty_blocker,
)


def _offload_mod() -> Any:
    return sys.modules.get("faraday_ops.offload")


def _run_tty(
    provider: Provider,
    argv: list[str],
    prompt: str,
    workdir: Path,
    child_env: dict[str, str],
    limit: float,
    marker: str,
    ignore: str = "",
    cancel: threading.Event | None = None,
    on_clean: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Drive an interactive client on a pty and watch it like a person would."""
    facade = _offload_mod()
    is_win_fn = getattr(facade, "_is_windows", _is_windows)
    kill_fn = getattr(facade, "_kill", _kill)
    subproc_mod = getattr(facade, "subprocess", subprocess)

    if is_win_fn():
        raise OffloadError(
            "tty mode needs a POSIX pty. Run this provider on the hub, or drive the "
            "Windows console client inside WSL/tmux."
        )
    import pty
    started = time.perf_counter()
    master, slave = pty.openpty()
    _set_winsize(slave)
    try:
        process = subproc_mod.Popen(
            argv,
            cwd=str(workdir),
            env=child_env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        os.close(master)
        os.close(slave)
        raise OffloadError(f"could not start {provider.binary}: {exc}") from exc
    os.close(slave)
    os.set_blocking(master, False)

    buffer = bytearray()
    sent_at: float | None = None
    done = False
    timed_out = False
    idle = False
    cancelled = False
    blocker = ""
    last_data = time.monotonic()
    mirrored = 0

    def mirror() -> None:
        nonlocal mirrored, on_clean
        if on_clean is None:
            return
        lines = _clean_tty(buffer.decode("utf-8", "replace")).splitlines()
        if len(lines) <= mirrored + 1:
            return  # hold the last line: a TUI may still repaint it
        fresh = lines[mirrored:-1]
        mirrored += len(fresh)
        try:
            on_clean("\n".join(fresh) + "\n")
        except Exception:  # noqa: BLE001 - a view must not kill a provider run
            on_clean = None

    try:
        while True:
            now = time.monotonic()
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            if now - started > limit:
                timed_out = True
                break
            if sent_at is None and now - started >= provider.startup_s:
                with contextlib.suppress(OSError):
                    # Enter must be a separate input event: Freebuff's TUI treats a
                    # prompt and \r sent in one pty write as pasted text, leaving
                    # the composer unsubmitted. Measured 2026-11-23 on 0.2.36.
                    os.write(master, prompt.encode("utf-8"))
                    time.sleep(0.15)
                    os.write(master, provider.submit_suffix.encode("utf-8"))
                sent_at = now
                last_data = now
            if sent_at is not None:
                # Both signals are line-anchored: a TUI echoes the instruction back,
                # so a substring match would fire on its own prompt.
                seen = _clean_tty(buffer.decode("utf-8", "replace"))
                if marker and any(line.strip() == marker for line in seen.splitlines()):
                    done = True
                    break
                found = _tty_blocker(seen, prompt, ignore)
                if found:
                    blocker = found
                    break
                if now - last_data >= provider.idle_s:
                    idle = True
                    break
            readable, _, _ = select.select([master], [], [], 0.2)
            if not readable:
                continue
            try:
                chunk = os.read(master, 65_536)
            except OSError:
                break
            if not chunk:
                break
            buffer.extend(chunk)
            last_data = time.monotonic()
            mirror()
    finally:
        if on_clean is not None:
            remaining = _clean_tty(buffer.decode("utf-8", "replace")).splitlines()[mirrored:]
            if remaining:
                with contextlib.suppress(Exception):
                    on_clean("\n".join(remaining) + "\n")
        with contextlib.suppress(OSError):
            os.write(master, provider.exit_keys.encode("utf-8"))
        time.sleep(0.3)
        kill_fn(process)
        with contextlib.suppress(OSError):
            os.close(master)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=5)

    duration_ms = int((time.perf_counter() - started) * 1000)
    cleaned, cut = _truncate(
        _clean_tty(buffer.decode("utf-8", "replace")), STDOUT_HEAD, keep="head"
    )
    if cancelled:
        ok, reason = False, "cancelled: another agent answered first (read-only run)"
    elif timed_out:
        ok, reason = False, f"timeout after {limit:.0f}s (tty); process group killed"
    elif blocker:
        ok, reason = False, f"blocked: {blocker}"
    elif idle and not done:
        ok, reason = False, (
            f"idle for {provider.idle_s:.0f}s without the completion marker; output may be "
            "partial, or the client is waiting for an approval it was not given"
        )
    elif not done:
        ok, reason = False, "the pty closed before the completion marker"
    elif not cleaned.strip():
        ok, reason = False, "completed but produced no readable output"
    else:
        ok, reason = True, "completed; output is unverified"
    return {
        "ok": ok,
        "ran": True,
        "reason": reason,
        "exit_code": process.returncode,
        "timed_out": timed_out,
        "duration_ms": duration_ms,
        "stdout": cleaned,
        "stderr": "",
        "truncated": cut,
        "done_marker_found": done,
        "blocked": bool(blocker),
        "blocker": blocker or None,
        "cancelled": cancelled,
    }


def _run_batch_streaming(
    provider: Provider,
    argv: list[str],
    workdir: Path,
    child_env: dict[str, str],
    limit: float,
    on_delta: Callable[[str], None] | None,
    cancel: threading.Event | None = None,
    brief_body: str = "",
    on_stderr: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run a batch provider and echo stdout as it is produced.

    The final report is built by `_complete_batch` from the same bytes the view
    saw, so streaming cannot change success, truncation or blocker detection.
    """
    facade = _offload_mod()
    kill_fn = getattr(facade, "_kill", _kill)
    subproc_mod = getattr(facade, "subprocess", subprocess)

    result: dict[str, Any] = {}
    started = time.perf_counter()
    try:
        process = subproc_mod.Popen(
            argv,
            cwd=str(workdir),
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            start_new_session=os.name != "nt",
        )
    except OSError as exc:
        result.update(
            {
                "ok": False,
                "reason": f"could not start {provider.binary}: {exc}",
                "ran": False,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            }
        )
        return result

    assert process.stdout is not None and process.stderr is not None
    stdout_raw: list[bytes] = []
    stderr_raw: list[bytes] = []
    hopeless = threading.Event()
    if provider.give_up_on:
        on_stderr = _giving_up(provider.give_up_on, hopeless, on_stderr)
    readers = [
        threading.Thread(
            target=_pump_fd,
            args=(process.stdout.fileno(), stdout_raw, on_delta),
            daemon=True,
            name="offload-stdout",
        ),
        threading.Thread(
            target=_pump_fd,
            args=(process.stderr.fileno(), stderr_raw, on_stderr),
            daemon=True,
            name="offload-stderr",
        ),
    ]
    for reader in readers:
        reader.start()

    timed_out = False
    cancelled = False
    deadline = started + limit
    try:
        while True:
            if cancel is not None and cancel.is_set():
                cancelled = True
                kill_fn(process)
                break
            if process.poll() is not None:
                break
            if hopeless.is_set():
                kill_fn(process)
                break
            if time.perf_counter() >= deadline:
                timed_out = True
                kill_fn(process)
                break
            time.sleep(0.05)
    except BaseException:  # we are being stopped: a helper must not go on writing with nobody to report it
        kill_fn(process)
        raise
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=5)
    for reader in readers:
        reader.join(timeout=2)
    for stream in (process.stdout, process.stderr):
        with contextlib.suppress(OSError):
            stream.close()

    stdout = b"".join(stdout_raw).decode("utf-8", "replace")
    stderr = b"".join(stderr_raw).decode("utf-8", "replace")
    duration_ms = int((time.perf_counter() - started) * 1000)
    result.update(
        {
            "streamed": bool(stdout),
            "streaming": True,
            "stream_error": False,
        }
    )
    return _complete_batch(
        result,
        provider,
        stdout,
        stderr,
        exit_code=process.returncode,
        duration_ms=duration_ms,
        limit=limit,
        timed_out=timed_out,
        cancelled=cancelled,
        brief_body=brief_body,
    )

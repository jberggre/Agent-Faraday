"""One way to run untrusted-ish renderers (xvfb-run).

Model-written code is compiled on the owner's desktop, so a `for (i=[0:1e7])`
or a deep `minkowski` must not be able to take the session down. This helper
gives every such subprocess the same limits:

* stdin is /dev/null;
* it runs in its own session, and on timeout the whole process group is killed,
  so the `Xvfb` under an `xvfb-run` wrapper dies with it;
* an address-space cap (`RLIMIT_AS`, default 4 GiB, `FARADAY_SUBPROCESS_MEM_MB`
  to change, 0 to disable) and a file-size cap (`RLIMIT_FSIZE`, 2 GiB);
  macOS does not allow an address-space cap, so there it is not set; the file-size cap and the timeout still apply.
* captured output is truncated to its last `max_output` bytes.

Raises `subprocess.TimeoutExpired` on timeout and `OSError` when the binary
cannot start, like `subprocess.run`.
"""
from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from typing import Any

MEM_ENV = "FARADAY_SUBPROCESS_MEM_MB"
DEFAULT_MEM_MB = 4096
FILE_LIMIT_BYTES = 2 * 1024**3
DEFAULT_MAX_OUTPUT = 1024 * 1024


def memory_limit_bytes() -> int | None:
    raw = os.environ.get(MEM_ENV, "")
    try:
        mb = int(raw) if raw.strip() else DEFAULT_MEM_MB
    except ValueError:
        mb = DEFAULT_MEM_MB
    return mb * 1024 * 1024 if mb > 0 else None


def _limiter(mem_bytes: int | None):
    darwin = sys.platform == "darwin"

    def apply() -> None:
        import resource

        if mem_bytes and not darwin:
            resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
        resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_LIMIT_BYTES, FILE_LIMIT_BYTES))

    return apply


def _tail(handle: Any, limit: int) -> str:
    handle.flush()
    size = handle.seek(0, os.SEEK_END)
    handle.seek(max(0, size - limit))
    return handle.read().decode("utf-8", errors="replace")


def run_limited(
    command: Sequence[str],
    *,
    timeout: float,
    mem_bytes: int | None = None,
    max_output: int = DEFAULT_MAX_OUTPUT,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    if mem_bytes is None:
        mem_bytes = memory_limit_bytes()
    posix = os.name == "posix"
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(
            list(command),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            env=env,
            start_new_session=posix,
            preexec_fn=_limiter(mem_bytes) if posix else None,
        )
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_group(process)
            raise subprocess.TimeoutExpired(list(command), timeout) from None
        finally:
            if process.poll() is None:
                _kill_group(process)
        # Reap stragglers the wrapper left behind (a clean exit can leave Xvfb).
        _kill_group(process, wait=False)
        return subprocess.CompletedProcess(
            list(command), process.returncode, _tail(out, max_output), _tail(err, max_output)
        )


def _kill_group(process: subprocess.Popen[Any], *, wait: bool = True) -> None:
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
    else:  # pragma: no cover - Windows has no process groups here
        with contextlib.suppress(OSError):
            process.kill()
    if wait:
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            process.wait(timeout=5)

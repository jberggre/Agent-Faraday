"""A registry of agent runs that are in flight right now.

See also: `agents.py` (the roster contract) and `workbench/agentdefs.py` (named sub-agent definitions).

One JSON file per run under the state directory: a pid, a provider, a kind and
a start time. A reader checks each pid and start time and reaps the entries
whose process is gone or whose run has aged out, so a provider that dies
without releasing its slot cannot make Faraday believe it is still busy.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

from . import paths

MAX_FILES = 200
SUBDIR = "active_agents"
SUFFIX = ".json"


def _directory(state_dir: Path | None, *, create: bool = False) -> Path:
    root = Path(state_dir) if state_dir is not None else paths.subdir("state")
    directory = root / SUBDIR
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    return directory


def _alive(pid: int) -> bool:
    """`os.kill(pid, 0)` probes existence; a refusal other than ESRCH means alive."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def register(
    provider: str,
    *,
    kind: str = "offload",
    state_dir: Path | None = None,
    watch_log: str | os.PathLike[str] | None = None,
    title: str = "",
) -> str:
    """Write one run's entry atomically and return its token."""
    directory = _directory(state_dir, create=True)
    token = uuid4().hex
    payload = {
        "pid": os.getpid(),
        "provider": str(provider),
        "kind": str(kind),
        "started": time.time(),
        "watch_log": str(watch_log) if watch_log else None,
        "title": str(title)[:200],
    }
    descriptor, temporary = tempfile.mkstemp(
        prefix=".active-agents-", suffix=".tmp", dir=str(directory)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(temporary, directory / f"{token}{SUFFIX}")
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
    return token


def release(token: str, *, state_dir: Path | None = None) -> None:
    """Remove one run's entry. A missing entry is already released."""
    if any(part and part in token for part in ("/", "\\", os.sep, os.altsep)):
        raise ValueError("an active-agent token must not contain a path separator")
    directory = _directory(state_dir)
    with contextlib.suppress(OSError):
        (directory / f"{token}{SUFFIX}").unlink()


def active(
    *,
    state_dir: Path | None = None,
    now: float | None = None,
    max_age_s: float = 7200.0,
) -> list[dict]:
    """Live entries, newest first; reap dead and aged-out runs while reading."""
    directory = _directory(state_dir)
    if not directory.is_dir():
        return []
    moment = time.time() if now is None else float(now)
    live: list[dict] = []
    candidates = sorted(directory.glob(f"*{SUFFIX}"))[:MAX_FILES]
    for path in candidates:
        if path.is_symlink():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        try:
            pid = int(payload["pid"])
            started = float(payload["started"])
        except (KeyError, TypeError, ValueError):
            continue
        if not _alive(pid) or moment - started > max_age_s:
            with contextlib.suppress(OSError):
                path.unlink()
            continue
        live.append(
            {
                "token": path.stem,
                "pid": pid,
                "provider": str(payload.get("provider") or ""),
                "kind": str(payload.get("kind") or "offload"),
                "started": started,
                "watch_log": str(payload.get("watch_log") or "") or None,
                "title": str(payload.get("title") or ""),
            }
        )
    live.sort(key=lambda entry: entry["started"], reverse=True)
    return live


@contextlib.contextmanager
def tracking(
    provider: str,
    *,
    kind: str = "offload",
    state_dir: Path | None = None,
    watch_log: str | os.PathLike[str] | None = None,
    title: str = "",
) -> Iterator[str | None]:
    """Register on enter, release on exit, and never fail the run for bookkeeping."""
    token: str | None = None
    with contextlib.suppress(OSError):
        token = register(
            provider,
            kind=kind,
            state_dir=state_dir,
            watch_log=watch_log,
            title=title,
        )
    try:
        yield token
    finally:
        if token is not None:
            with contextlib.suppress(OSError):
                release(token, state_dir=state_dir)


def count(*, state_dir: Path | None = None, now: float | None = None) -> int:
    """How many runs are live right now."""
    return len(active(state_dir=state_dir, now=now))

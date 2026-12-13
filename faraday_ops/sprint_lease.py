"""GPU lease, desk presence checks and sprint write allowlist."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import budget as budget_mod
from . import config as config_mod

try:  # POSIX; the hub is Linux and a lease without an atomic guard is not a lease
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX dev shells
    fcntl = None  # type: ignore[assignment]

DEFAULT_LEASE = "~/.faraday/gpu.lease"
INTERACTIVE = "interactive"

# Even if a config lists one of these, a sprint cannot write it.
PROTECTED = (
    "SOUL.md",
    "AGENTS.md",
    "bootstrap.sh",
    "config/",
    ".githooks/",
    ".github/",
    "deploy/systemd/",
    ".git/",
)


def _sprint_mod() -> Any:
    return sys.modules.get("faraday_ops.sprint")


class SprintAborted(RuntimeError):
    """A budget, a thermal reading or the lease stopped the run. Always recorded."""

    def __init__(self, reason: str, *, kind: str = "aborted") -> None:
        super().__init__(reason)
        self.reason = reason
        self.kind = kind


# --------------------------------------------------------------------------
# Lease
# --------------------------------------------------------------------------
def lease_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    chosen = path or config_mod.get(cfg, "daemon", "lease_file", default=DEFAULT_LEASE)
    return Path(str(chosen)).expanduser()


def read_lease(path: str | os.PathLike[str]) -> dict[str, Any] | None:
    try:
        parsed = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _expiry(payload: dict[str, Any]) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(payload.get("expires") or ""))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def write_lease(path: str | os.PathLike[str], payload: dict[str, Any]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, target)
    return target


@contextlib.contextmanager
def _lease_guard(path: str | os.PathLike[str]):
    """Serialise the read-check-write window with a sibling `flock`.

    The JSON file is a projection, not a mutex. Without this lock two acquirers
    can both read "absent" and both write a lease, which is exactly the race the
    old read-then-write had. The lock file is never deleted: unlinking a lock
    file under a waiter is the classic way to hand out two locks.
    """
    target = Path(str(path) + ".lock")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a+", encoding="utf-8") as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def acquire(
    path: str | os.PathLike[str],
    owner: str,
    *,
    pid: int | None = None,
    ttl_s: float = 120.0,
    now: datetime | None = None,
    interactive: bool = False,
    front: bool = False,
    after_front: bool = False,
) -> dict[str, Any]:
    """Take the lease atomically. Interactive always wins; a sprint never steals.

    `front` marks a run the owner started; `after_front` is for a run nobody is waiting for, which does not
    take the lease from one that is marked.

    Each acquisition carries a random `token`, so a holder that is preempted and
    loses the lease cannot release (or later unload) a lease that now belongs to
    someone else, even when the owner string happens to match.
    """
    moment = now or datetime.now(UTC)
    token = uuid.uuid4().hex
    with _lease_guard(path):
        existing = read_lease(path)
        holder = str((existing or {}).get("owner") or "")
        expiry = _expiry(existing or {})
        live = bool(existing) and expiry is not None and expiry > moment

        if interactive:
            # Preemption is the `interactive` flag; the recorded owner stays what
            # the caller said, so a drive releases the lease it actually took.
            if after_front and _is_front(existing, moment):
                return {"ok": False, "owner": holder, "reason": "the owner's run goes first"}
            recorded = owner or INTERACTIVE
            payload = {
                "owner": recorded,
                "pid": pid or os.getpid(),
                "acquired_at": moment.isoformat(),
                "expires": (moment + timedelta(seconds=ttl_s)).isoformat(),
                "token": token,
            }
            if front:
                payload["front"] = True
            write_lease(path, payload)
            return {
                "ok": True,
                "preempted": bool(live and holder != recorded),
                "owner": recorded,
                "token": token,
            }

        if live and holder != owner:
            return {
                "ok": False,
                "owner": holder,
                "reason": f"gpu lease held by {holder} until {expiry.isoformat() if expiry else '?'}",
            }
        payload = {
            "owner": owner,
            "pid": pid or os.getpid(),
            "acquired_at": moment.isoformat(),
            "expires": (moment + timedelta(seconds=ttl_s)).isoformat(),
            "token": token,
        }
        write_lease(path, payload)
        return {"ok": True, "preempted": False, "owner": owner, "token": token}


def _is_front(lease: dict[str, Any] | None, moment: datetime) -> bool:
    """A run the owner started holds it, has not run out of time and its process is still there."""
    if not lease or lease.get("front") is not True:
        return False
    expiry = _expiry(lease)
    if expiry is None or expiry <= moment:
        return False
    pid = lease.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        pass  # it is there and belongs to somebody else
    return True


def front_held(path: str | os.PathLike[str], token: str = "", *, now: datetime | None = None) -> bool:
    """Does a run the owner started hold the lease, and is it not the one with `token`?"""
    lease = read_lease(path)
    return _is_front(lease, now or datetime.now(UTC)) and str((lease or {}).get("token") or "") != token


def release(
    path: str | os.PathLike[str],
    owner: str,
    *,
    token: str | None = None,
) -> bool:
    """Release only our own lease, atomically; never someone else's.

    `token` is optional for older callers (drive, weekly), but a caller that has
    one passes it: owner strings repeat across runs, acquisition tokens do not.
    """
    with _lease_guard(path):
        existing = read_lease(path)
        if not existing or str(existing.get("owner") or "") != owner:
            return False
        if token and str(existing.get("token") or "") != token:
            return False
        try:
            Path(path).unlink()
        except OSError:
            return False
        return True


def lease_held_by_interactive(path: str | os.PathLike[str], *, now: datetime | None = None) -> bool:
    existing = read_lease(path)
    if not existing or str(existing.get("owner") or "") != INTERACTIVE:
        return False
    expiry = _expiry(existing)
    return expiry is None or expiry > (now or datetime.now(UTC))


# --------------------------------------------------------------------------
# Presence
# --------------------------------------------------------------------------
def _idle_ms() -> tuple[int | None, str]:
    # X11 idle time needs no package: `desktop.idle_ms` uses the screen-saver
    # extension. xprintidle used to be the only source, and on a machine without
    # it every sprint blocked as "presence unmeasured".
    from . import desktop as desktop_mod

    facade = _sprint_mod()
    shutil_mod = getattr(facade, "shutil", shutil)

    idle, _ = desktop_mod.idle_ms()
    if idle is not None:
        return idle, ""
    binary = shutil_mod.which("xprintidle")
    if not binary:
        return None, "no idle source: python-xlib screen-saver unavailable and xprintidle missing"
    try:
        result = subprocess.run(
            [binary], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"xprintidle failed: {exc}"
    text = (result.stdout or "").strip()
    if result.returncode != 0 or not text.isdigit():
        return None, f"xprintidle exit {result.returncode}"
    return int(text), ""


def idle_ms() -> tuple[int | None, str]:
    """How long since the owner touched the desk; unknown is `(None, why)`."""
    fn = getattr(_sprint_mod(), "_idle_ms", _idle_ms)
    return fn()


def presence(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    own_pids: set[int] | None = None,
    lease: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Is someone using this machine? Unknown counts as yes."""
    facade = _sprint_mod()
    bmod = getattr(facade, "budget_mod", budget_mod)
    idle_fn = getattr(facade, "_idle_ms", _idle_ms)
    lease_path_fn = getattr(facade, "lease_path", lease_path)

    checks: list[dict[str, Any]] = []
    path = lease if lease is not None else lease_path_fn(cfg)
    interactive = lease_held_by_interactive(path, now=now)
    checks.append(
        {
            "check": "lease",
            "busy": interactive,
            "detail": "interactive session holds it" if interactive else "free",
        }
    )
    if interactive:
        return {"busy": True, "reason": "interactive session holds the gpu lease", "checks": checks}

    if not os.environ.get("DISPLAY") and not os.environ.get("XDG_SESSION_ID"):
        # A daemon started by systemd has no DISPLAY even when the owner is at
        # the desk. Treating that as "nobody here" is how a sprint competes with
        # the person using the machine, so the default is busy; headless is an
        # explicit declaration, never an inference from a missing variable.
        if config_mod.get(cfg, "daemon", "assume_headless", default=False):
            checks.append(
                {"check": "session", "busy": False, "detail": "headless mode declared"}
            )
            return {
                "busy": False,
                "reason": "daemon.assume_headless is set; no desk to compete with",
                "checks": checks,
            }
        checks.append(
            {"check": "session", "busy": True, "detail": "no DISPLAY or XDG_SESSION_ID"}
        )
        return {
            "busy": True,
            "reason": (
                "no graphical session on this process; treating the desk as in use "
                "(set daemon.assume_headless to allow a headless run)"
            ),
            "checks": checks,
        }

    idle, detail = idle_fn()
    if idle is None:
        checks.append({"check": "idle", "busy": True, "detail": detail})
        return {
            "busy": True,
            "reason": f"presence is unmeasured ({detail}); treating the desk as in use",
            "checks": checks,
        }
    limit_ms = float(config_mod.get(cfg, "daemon", "idle_min_s", default=120)) * 1000.0
    desk_busy = idle < limit_ms
    checks.append({"check": "idle", "busy": desk_busy, "detail": f"idle {idle / 1000:.0f}s"})
    if desk_busy:
        return {"busy": True, "reason": f"desk in use (idle {idle / 1000:.0f}s)", "checks": checks}

    usage, why = bmod.compute_usage()
    mine = set(own_pids or set()) | {os.getpid()}
    foreign = {pid: memory for pid, memory in usage.items() if pid not in mine}
    # A desktop app holding a few MiB is not work. A render or inference job is.
    # Unknown memory stays significant: ignoring it would be the same guess the
    # presence gate exists to avoid.
    floor_mb = float(config_mod.get(cfg, "daemon", "foreign_gpu_floor_mb", default=512))
    active = {
        pid: memory
        for pid, memory in foreign.items()
        if memory is None or memory >= floor_mb
    }
    detail = why or ", ".join(
        f"{pid}:{memory} MB" if memory is not None else f"{pid}:?"
        for pid, memory in sorted(active.items())
    )
    checks.append({"check": "gpu pids", "busy": bool(active), "detail": detail})
    if active:
        return {"busy": True, "reason": f"gpu compute by pid(s) {sorted(active)}", "checks": checks}
    if foreign:
        ignored = ", ".join(f"{pid}:{memory} MB" for pid, memory in sorted(foreign.items()))
        checks.append(
            {
                "check": "gpu pids ignored",
                "busy": False,
                "detail": f"{ignored} below {floor_mb:g} MB",
            }
        )
    return {"busy": False, "reason": "idle and no foreign compute", "checks": checks}


# --------------------------------------------------------------------------
# Allowlist
# --------------------------------------------------------------------------
def protected_reason(relpath: str) -> str:
    # removeprefix, not lstrip("./"): lstrip strips every leading dot, so
    # `.githooks/x` became `githooks/x` and matched nothing.
    text = relpath.replace(os.sep, "/").strip()
    while text.startswith("./"):
        text = text.removeprefix("./")
    for rule in PROTECTED:
        if text == rule.rstrip("/") or text.startswith(rule):
            return f"{rule} is Tier 4 and never writable by a sprint"
    return ""


def may_write(cfg: dict[str, Any], relpath: str) -> tuple[bool, str]:
    """Deny by default. A protected path is refused before the allowlist is read."""
    text = str(relpath).replace(os.sep, "/").strip()
    if not text or text.startswith("/") or ".." in Path(text).parts:
        return False, f"{relpath!r} is not a relative path inside the repository"
    blocked = protected_reason(text)
    if blocked:
        return False, blocked
    allowed = config_mod.get(cfg, "daemon", "sprint", "writable", default=[]) or []
    for prefix in allowed:
        rule = str(prefix).replace(os.sep, "/")
        if text == rule.rstrip("/") or text.startswith(rule):
            return True, ""
    return False, f"{text} is outside daemon.sprint.writable"

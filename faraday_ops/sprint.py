"""One bounded, leased attempt at a job — and exactly one outcome.

The blueprint's sprint was a wall clock and a tool-call count. That is not enough
to make an unattended run safe, so a sprint here is bounded five ways (time,
tool calls, gate runs, tokens, GPU minutes) and three ways in (thermal, presence,
budget). Every one of them ends the same way: a checkpoint, a journal line and
one of three outcomes — `needs_owner`, `branch`, or `blocked` with a reason.

Three design points matter more than the rest:

* **The lease, not a signal.** `~/.faraday/gpu.lease` is how preemption is
  observable. An interactive session takes it unconditionally; a sprint takes it
  only when it is free, expired, or already ours. Presence that cannot be
  measured counts as busy, because the cost of guessing wrong is competing with
  the person using the machine.
* **The unload is the preemption.** With `OLLAMA_MAX_LOADED_MODELS=1` the model
  holds the card. Every exit path posts `keep_alive: 0`, which is what lets the
  dispatcher load; the SIGTERM alone frees nothing.
* **Deny wins.** A sprint may only write inside `daemon.sprint.writable`, and
  `SOUL.md`, `config/`, `bootstrap.sh`, `.githooks/`, `.github/` and
  `deploy/systemd/` are refused even if someone adds them to that list. Tier 4 is
  blocked in code (docs/DAEMON.md section 6).
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import autonomy as autonomy_mod
from . import budget as budget_mod
from . import config as config_mod
from . import eye_publish
from . import goals as goals_mod
from . import initiative as initiative_mod
from . import journal as journal_mod
from . import needs_owner as needs_owner_mod
from . import telemetry as telemetry_mod
from . import work_queue as queue_mod
from . import plugin_api

# Resolved lazily so importing this module does not load plugins. Tests may
# monkeypatch `sprint.research_mod` directly.
research_mod = None


def _research():
    if research_mod is not None:
        return research_mod
    return next(iter(plugin_api.active().research_backends.values()), None)

try:  # POSIX; the hub is Linux and a lease without an atomic guard is not a lease
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX dev shells
    fcntl = None  # type: ignore[assignment]

DEFAULT_LEASE = "~/.faraday/gpu.lease"
DEFAULT_WALL_MINUTES = 40.0
DEFAULT_TOOL_CALLS = 25
DEFAULT_GATE_RUNS = 10
DEFAULT_TOKENS = 60_000
DEFAULT_SPRINT_COOLDOWN_S = 900.0
DEFAULT_PLANNING_COOLDOWN_S = 3600.0
CHECKPOINT_NAME = "sprint_checkpoint.json"
SKIP_NAME = "skip.request"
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

    idle, _ = desktop_mod.idle_ms()
    if idle is not None:
        return idle, ""
    binary = shutil.which("xprintidle")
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
    return _idle_ms()


def presence(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    own_pids: set[int] | None = None,
    lease: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Is someone using this machine? Unknown counts as yes."""
    checks: list[dict[str, Any]] = []
    path = lease if lease is not None else lease_path(cfg)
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

    idle, detail = _idle_ms()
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

    usage, why = budget_mod.compute_usage()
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


# --------------------------------------------------------------------------
# Budget
# --------------------------------------------------------------------------
@dataclass
class SprintBudget:
    wall_seconds: float = DEFAULT_WALL_MINUTES * 60.0
    max_tool_calls: int = DEFAULT_TOOL_CALLS
    max_gate_runs: int = DEFAULT_GATE_RUNS
    max_tokens: int = DEFAULT_TOKENS
    max_gpu_minutes: float = budget_mod.DEFAULT_DAILY_MINUTES


def sprint_budget(cfg: dict[str, Any]) -> SprintBudget:
    node = config_mod.get(cfg, "daemon", "sprint", default={}) or {}
    return SprintBudget(
        wall_seconds=float(node.get("max_wall_minutes", DEFAULT_WALL_MINUTES)) * 60.0,
        max_tool_calls=int(node.get("max_tool_calls", DEFAULT_TOOL_CALLS)),
        max_gate_runs=int(node.get("max_gate_runs", DEFAULT_GATE_RUNS)),
        max_tokens=int(node.get("max_tokens", DEFAULT_TOKENS)),
        max_gpu_minutes=budget_mod.daily_cap(cfg),
    )


@dataclass
class SprintContext:
    """The counters, and the one function every step calls before it spends."""

    cfg: dict[str, Any]
    run_id: str
    budget: SprintBudget
    started: float = field(default_factory=time.monotonic)
    tool_calls: int = 0
    gate_runs: int = 0
    tokens: int = 0
    gpu_minutes: float = 0.0
    step_label: str = "starting"
    clock: Callable[[], float] = time.monotonic
    # Set once the lease is taken. A step re-reads it, so an interactive session
    # that takes over during a long run stops the next step rather than being
    # noticed only at the next sprint.
    lease_path: Path | None = None
    lease_owner: str = ""
    lease_ttl_s: float = 120.0

    def check(self) -> None:
        elapsed = self.clock() - self.started
        if elapsed > self.budget.wall_seconds:
            raise SprintAborted(
                f"wall clock {elapsed / 60:.0f} min exceeded {self.budget.wall_seconds / 60:.0f} min"
            )
        if self.tool_calls > self.budget.max_tool_calls:
            raise SprintAborted(f"{self.tool_calls} tool calls exceeded {self.budget.max_tool_calls}")
        if self.gate_runs > self.budget.max_gate_runs:
            raise SprintAborted(f"{self.gate_runs} gate runs exceeded {self.budget.max_gate_runs}")
        if self.tokens > self.budget.max_tokens:
            raise SprintAborted(f"{self.tokens} tokens exceeded {self.budget.max_tokens}")
        if self.gpu_minutes >= self.budget.max_gpu_minutes:
            raise SprintAborted(
                f"{self.gpu_minutes:.0f} GPU minutes reached the daily cap "
                f"{self.budget.max_gpu_minutes:.0f}"
            )
        if self.lease_path is not None:
            holder = str((read_lease(self.lease_path) or {}).get("owner") or "")
            if holder != self.lease_owner:
                raise SprintAborted(
                    f"the gpu lease moved to {holder or 'nobody'}; interactive always wins",
                    kind="preempted",
                )
        if queue_mod.journal_path(self.cfg).parent.joinpath(SKIP_NAME).exists():
            raise SprintAborted("an owner asked to skip this sprint", kind="skipped")
        if config_mod.data_dir(self.cfg).joinpath("STOP").exists():
            raise SprintAborted("the STOP file is present", kind="stopped")

    def step(self, label: str, *, tool_call: bool = False) -> None:
        self.step_label = label
        if tool_call:
            self.tool_calls += 1
        self.check()

    def add_tokens(self, count: int) -> None:
        self.tokens += max(0, int(count or 0))
        self.check()

    def add_gate_run(self) -> None:
        self.gate_runs += 1
        self.check()

    def snapshot(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "step": self.step_label,
            "tool_calls": self.tool_calls,
            "gate_runs": self.gate_runs,
            "tokens": self.tokens,
            "gpu_minutes": round(self.gpu_minutes, 2),
            "wall_seconds": round(self.clock() - self.started, 1),
            "lease": self.lease_owner,
            "limits": {
                "wall_seconds": self.budget.wall_seconds,
                "tools": self.budget.max_tool_calls,
                "gate_runs": self.budget.max_gate_runs,
                "tokens": self.budget.max_tokens,
                "gpu_minutes": self.budget.max_gpu_minutes,
            },
        }


# --------------------------------------------------------------------------
# Worktrees and the transient unit
# --------------------------------------------------------------------------
SPRINT_BRANCH_PREFIX = "faraday/auto-"


def worktree_root(cfg: dict[str, Any]) -> Path:
    """Sprints keep their own root: self-build and the owner share `.worktrees/`."""
    configured = config_mod.get(
        cfg, "daemon", "sprint", "worktree_root", default=".worktrees/sprint"
    )
    return config_mod.REPO_ROOT / str(configured)


def _worktree_branches() -> dict[str, str]:
    """Resolved worktree path -> branch name, from `git worktree list`."""
    listed = git(["worktree", "list", "--porcelain"])
    branches: dict[str, str] = {}
    current = ""
    for line in str(listed.get("stdout") or "").splitlines():
        if line.startswith("worktree "):
            current = str(Path(line[len("worktree "):]).resolve())
        elif line.startswith("branch ") and current:
            branches[current] = line[len("branch "):].removeprefix("refs/heads/")
    return branches


def git(args: list[str], *, cwd: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(cwd or config_mod.REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "reason": str(exc), "stdout": "", "returncode": -1}
    return {
        "ok": result.returncode == 0,
        "reason": (result.stderr or "").strip()[:400],
        "stdout": (result.stdout or "").strip(),
        "returncode": result.returncode,
    }


def create_worktree(cfg: dict[str, Any], run_id: str) -> dict[str, Any]:
    root = worktree_root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    path = root / run_id
    branch = f"{SPRINT_BRANCH_PREFIX}{run_id}"
    outcome = git(["worktree", "add", str(path), "-b", branch])
    if not outcome["ok"]:
        return {"ok": False, "reason": outcome["reason"], "path": str(path), "branch": branch}
    return {"ok": True, "reason": "", "path": str(path), "branch": branch}


def commit_worktree(
    cfg: dict[str, Any], worktree: str | os.PathLike[str], files: list[str], *, title: str, run_id: str
) -> dict[str, Any]:
    """Commit inside the worktree only. Never push, never touch main."""
    allowed: list[str] = []
    refused: list[dict[str, str]] = []
    for name in files:
        okay, why = may_write(cfg, name)
        (allowed if okay else refused).append(name if okay else {"path": name, "reason": why})
    if refused:
        return {"ok": False, "reason": "refused by the allowlist", "refused": refused, "commit": None}
    if not allowed:
        return {"ok": False, "reason": "nothing to commit", "refused": [], "commit": None}
    added = git(["add", "--", *allowed], cwd=worktree)
    if not added["ok"]:
        return {"ok": False, "reason": added["reason"], "refused": [], "commit": None}
    message = f"{title}\n\nSprint {run_id}. Unverified until the gate and a human pass it."
    committed = git(["commit", "-m", message], cwd=worktree)
    if not committed["ok"]:
        return {"ok": False, "reason": committed["reason"], "refused": [], "commit": None}
    head = git(["rev-parse", "--short", "HEAD"], cwd=worktree)
    return {
        "ok": True,
        "reason": "",
        "refused": [],
        "commit": head["stdout"],
        "files": allowed,
        "branch": f"faraday/auto-{run_id}",
    }


def prune_worktrees(
    cfg: dict[str, Any],
    *,
    keep: int | None = None,
    older_than_days: float | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """A worktree per sprint is gigabytes; retention is not optional."""
    node = config_mod.get(cfg, "daemon", "sprint", default={}) or {}
    retain = int(node.get("keep_worktrees", 3) if keep is None else keep)
    max_days = float(
        node.get("worktree_max_age_days", 7) if older_than_days is None else older_than_days
    )
    root = worktree_root(cfg)
    if not root.is_dir():
        return {"ok": True, "removed": [], "kept": 0}
    moment = now or datetime.now(UTC)
    # Only a worktree on a sprint branch is ours to remove; anything else under
    # this root (an owner's feature, a night shift) is left alone.
    branches = _worktree_branches()
    entries = [
        entry
        for entry in root.iterdir()
        if entry.is_dir()
        and branches.get(str(entry.resolve()), "").startswith(SPRINT_BRANCH_PREFIX)
    ]
    entries.sort(key=lambda entry: entry.stat().st_mtime, reverse=True)
    removed: list[str] = []
    for index, entry in enumerate(entries):
        age_days = (moment.timestamp() - entry.stat().st_mtime) / 86400.0
        if index < retain and age_days <= max_days:
            continue
        outcome = git(["worktree", "remove", "--force", str(entry)])
        if outcome["ok"]:
            removed.append(entry.name)
    return {"ok": True, "removed": removed, "kept": min(retain, len(entries)) - len(removed)}


def transient_command(
    cfg: dict[str, Any], argv: list[str], *, unit: str, env: dict[str, str] | None = None
) -> list[str]:
    """The `systemd-run` wrapper: one cgroup per sprint, so a stop stops the tree.

    `--wait` makes the parent hold until the unit exits, and `--pipe` lets it read
    the child's output; together they turn the unit into a supervised call rather
    than a fire-and-forget launch. `--setenv` carries the graphical session and the
    data directory across, because the user manager's environment is not the
    shell's: without `DISPLAY` the child would report "nobody at the desk" and skip
    the presence gate it exists to obey.
    """
    node = config_mod.get(cfg, "daemon", "sprint", default={}) or {}
    command = [
        "systemd-run",
        "--user",
        "--quiet",
        "--wait",
        "--pipe",
        f"--unit={unit}",
        "--property=KillMode=control-group",
        f"--property=MemoryMax={node.get('memory_max', '8G')}",
        f"--property=CPUQuota={node.get('cpu_quota', '60%')}",
        "--property=Nice=10",
        "--collect",
        f"--working-directory={config_mod.REPO_ROOT}",
    ]
    for key, value in (env or {}).items():
        command.append(f"--setenv={key}={value}")
    command.extend(argv)
    return command


# --------------------------------------------------------------------------
# Model lifecycle
# --------------------------------------------------------------------------
def _post(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def unload_model(
    cfg: dict[str, Any],
    *,
    model: str | None = None,
    post: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """`keep_alive: 0` is what frees the VRAM the dispatcher needs next."""
    chosen = model or str(
        config_mod.get(cfg, "models", "roster", "builder", "model", default="") or ""
    )
    if not chosen:
        return {"ok": False, "model": "", "reason": "no model configured to unload"}
    host = str(
        config_mod.get(cfg, "models", "local_ollama_host", default="http://127.0.0.1:11434")
    ).rstrip("/")
    sender = post or _post
    try:
        sender(f"{host}/api/generate", {"model": chosen, "keep_alive": 0, "prompt": ""}, 30.0)
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return {"ok": False, "model": chosen, "reason": f"unload did not complete: {exc}"}
    if post is None:
        from . import gpu as gpu_mod

        gpu_mod.unload_llama_models(cfg)
    return {"ok": True, "model": chosen, "reason": ""}


# --------------------------------------------------------------------------
# The run projection and the checkpoint
# --------------------------------------------------------------------------
def checkpoint_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else config_mod.data_dir(cfg) / CHECKPOINT_NAME


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def write_heartbeat(
    cfg: dict[str, Any],
    ctx: SprintContext,
    *,
    job: dict[str, Any],
    started_at: str,
    run_path: str | os.PathLike[str] | None = None,
    status: str = "working",
) -> Path:
    """Rewrite the projection's heartbeat. It is never read to decide anything."""
    target = Path(run_path) if run_path else telemetry_mod.run_path(cfg)
    _atomic_json(
        target,
        {
            "status": status,
            "sprint_id": ctx.run_id,
            "task_title": job.get("title"),
            "why_chosen": job.get("eligibility") or job.get("goal") or "hygiene",
            "branch": "",
            "step": ctx.step_label,
            "started_at": started_at,
            "heartbeat_at": datetime.now(UTC).isoformat(),
            "artifacts": [],
            "budget": ctx.snapshot(),
        },
    )
    return target


class _SprintMonitor:
    """Keep the heartbeat moving and fold GPU samples into the day.

    A thread, because dispatch blocks. Sampling only before and after a run is
    what made a 20-minute generation count as the five-minute cap on the gap; a
    sample every `gpu_sample_s` (15 by default) is the plan's measurement. The
    heartbeat is written from the same beat so a reader can tell "working" from
    "crashed" without asking the model anything.
    """

    def __init__(
        self,
        *,
        cfg: dict[str, Any],
        ctx: SprintContext,
        job: dict[str, Any],
        run_path: Path,
        interval: float,
        sampler: Callable[[], budget_mod.GpuSample],
        record: Callable[..., dict[str, Any]],
        started_at: str,
    ) -> None:
        self.cfg = cfg
        self.ctx = ctx
        self.job = job
        self.run_path = run_path
        self.interval = interval
        self.sampler = sampler
        self.record = record
        self.started_at = started_at
        self.errors: list[str] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name=f"gpu-{ctx.run_id}", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=10)

    def beat(self) -> None:
        """One beat; any failure is an error line, never a dead thread.

        A dead monitor stops renewing the lease (which then expires mid-sprint)
        and stops moving `ctx.gpu_minutes`, so the per-sprint cap goes blind.
        """
        try:
            self._beat()
        except Exception as exc:  # noqa: BLE001 - a monitor must not die
            self.errors.append(f"{type(exc).__name__}: {exc}")

    def _beat(self) -> None:
        if self.ctx.lease_path is not None:
            # Renew only while we are still the holder. If an interactive session
            # took it — or it was released from outside — record that and let the
            # next `ctx.check()` abort; never recreate a lease somebody else owns.
            holder = str((read_lease(self.ctx.lease_path) or {}).get("owner") or "")
            if holder != self.ctx.lease_owner:
                self.errors.append(f"lease moved to {holder or 'nobody'}")
            else:
                renewed = acquire(
                    self.ctx.lease_path,
                    self.ctx.lease_owner,
                    ttl_s=self.ctx.lease_ttl_s,
                )
                if not renewed.get("ok"):
                    self.errors.append(str(renewed.get("reason") or "lease renew refused"))
        try:
            # Credit this monitor's own interval, not record_sample's 15 s
            # default: the first beat of a run has no previous reading to
            # measure a gap from, and a fresh day must not be billed a quarter
            # minute for a sprint that has just started.
            record = self.record(self.cfg, sample=self.sampler(), seconds=self.interval)
        except Exception as exc:  # noqa: BLE001 - a monitor must not kill the sprint
            self.errors.append(f"{type(exc).__name__}: {exc}")
            return
        self.ctx.gpu_minutes = float(record.get("minutes") or self.ctx.gpu_minutes)
        write_heartbeat(
            self.cfg,
            self.ctx,
            job=self.job,
            started_at=self.started_at,
            run_path=self.run_path,
        )

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self.beat()


def journal(cfg: dict[str, Any], record: dict[str, Any], *, path: str | os.PathLike[str] | None = None) -> None:
    target = Path(path) if path else queue_mod.journal_path(cfg)
    journal_mod.write(target, record)


def planning_cooldown_s(cfg: dict[str, Any]) -> float:
    return float(
        config_mod.get(
            cfg,
            "daemon",
            "planning_cooldown_s",
            default=DEFAULT_PLANNING_COOLDOWN_S,
        )
    )


def planning_enabled(cfg: dict[str, Any]) -> bool:
    return bool(config_mod.get(cfg, "daemon", "planning_enabled", default=False))


def _recent_journal(cfg: dict[str, Any], limit: int = 10) -> list[str]:
    """What the deterministic queue just did, without dumping the whole journal."""
    path = queue_mod.journal_path(cfg)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    produced: list[str] = []
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        action = str(record.get("action") or record.get("event") or "record")
        job = str(record.get("job") or "")
        at = str(record.get("at") or "")[:19]
        # No detail text: a stale-order line can carry a customer's title, and a
        # prompt is a place text leaves the machine. The job id is enough history.
        produced.append(" ".join(part for part in (at, action, job) if part))
    return produced


def _planning_prompt(cfg: dict[str, Any], job: dict[str, Any]) -> str:
    """A deep-thinking prompt, using objective facts and no private goal notes."""
    goals_file = goals_mod.load(cfg)
    goals = goals_file.goals
    lines = [
        (
            "Deep thinking round. The deterministic action list is empty: there is no "
            "stale order, margin alert, research request, open owner decision or "
            "pending initiative action to execute."
        ),
        "",
        (
            "Primary objectives (from the owner's goals file; private notes are not "
            "included):"
        ),
    ]
    for goal in goals:
        parts = [f"- {goal.id}: {goal.title}"]
        if goal.metric:
            parts.append(f"metric={goal.metric}")
        if goal.target:
            parts.append(f"target={goal.target}")
        if goal.horizon:
            parts.append(f"horizon={goal.horizon}")
        if goal.source:
            parts.append(f"source={goal.source}")
        parts.append(f"weight={goal.weight:g}")
        lines.append("; ".join(parts))
    rows = autonomy_mod.coverage(goals)
    uncovered = [row["facet"] for row in rows.values() if not row["covered"]]
    if uncovered:
        lines.extend(["", "Facets with no goal at all right now: " + ", ".join(uncovered)])
    lines.append(
        "Facet coverage: "
        + ", ".join(f"{row['facet']}={len(row['goals'])}" for row in rows.values())
    )
    done = initiative_mod.recent(cfg)
    if done:
        lines.extend(["", "Recent initiative actions (newest last; do not repeat these):"])
        for item in done:
            lines.append(
                f"- {item['status']} {item['kind']} {item['goal']}: {item['title']}"
            )
    recent = _recent_journal(cfg)
    if recent:
        lines.extend(["", "Recent deterministic journal (newest last):"])
        lines.extend(f"- {line}" for line in recent)
    lines.extend(
        [
            "",
            (
                "Decide the next best concrete actions that serve these objectives. "
                "Do not re-rank or restate the existing queue; it is empty. Return only "
                "a fenced JSON array, at most 3 actions, in this shape:"
            ),
            (
                '[{"kind":"research","goal":"<goal id>","title":"...",'
                '"detail":"...","subject":"..."},'
                ' {"kind":"proposal","goal":"<goal id>","title":"...",'
                '"detail":"..."}]'
            ),
            (
                "A research action must be answerable from public sources and must name "
                "the subject to look up. A proposal action is a decision only the owner "
                "can make; name the evidence and the exact decision needed."
            ),
            (
                "No action may spend money, message a customer, publish, upload, change "
                "config, or edit the goals file. Do not invent a measurement: say what "
                "would prove the action worked. Prefer an action Faraday can complete "
                "without the owner, and do not repeat an action already done recently."
            ),
        ]
    )
    return "\n".join(lines)


def prompt_for(job: dict[str, Any], cfg: dict[str, Any] | None = None) -> str:
    """The task handed to a model: the job's own words, never the goals file.

    A planning round is the one exception: it needs the objectives it is planning
    for. It gets titles, metrics, targets and weights, never the owner's notes.

    The goals file is the family's and the company's intent; its notes stay on
    this machine. A job carries a goal *id*, which is enough to name the work.

    When `cfg` is given, a cached print brief for the job's subject is included
    with its source URLs. It is read from disk, never fetched: a prompt must not
    block a sprint on a search API.
    """
    if job.get("kind") == "planning_round" and cfg is not None:
        return _planning_prompt(cfg, job)
    title = str(job.get("title") or job.get("id") or "the next task")
    detail = str(job.get("detail") or job.get("payload") or "")

    goal = str(job.get("goal") or "")
    lines = [title]
    if goal:
        lines.append(f"Serves goal: {goal}")
    if detail:
        lines.append(f"Context: {detail}")
    if cfg is not None:
        subject = str((job.get("payload") or {}).get("subject") or "")
        research = _research()
        research_text = research.brief_text(cfg, subject) if subject and research is not None else ""
        if research_text:
            lines.append("Sourced print research \u2014 read it, cite it, do not assume more:")
            lines.append(research_text)
    lines.append(
        "Propose the smallest concrete next step. Name the files it touches, the "
        "command that would prove it, and what would make it wrong. Do not invent "
        "a measurement; say what you would measure."
    )
    return "\n".join(lines)


def _dispatch_runner(cfg: dict[str, Any], job: dict[str, Any], ctx: SprintContext) -> dict[str, Any]:
    """One roster agent, one task, one turn — the repo's existing contract."""
    from . import runner as runner_mod

    ctx.step("asking the roster agent", tool_call=True)
    report = runner_mod.run_agent(
        cfg,
        str(job.get("agent") or "architect"),
        str(job.get("task") or "design_review"),
        prompt_for(job, cfg),
    )
    tokens = int(report.get("tokens_total") or 0)
    if tokens:
        ctx.add_tokens(tokens)
    ctx.step("model answered")
    return {
        "outcome": "needs_owner" if report.get("ok") else "blocked",
        "title": f"Proposal: {job.get('title') or job.get('id')}",
        "detail": str(report.get("text") or report.get("reason") or ""),
        "reason": str(report.get("reason") or ""),
        "tokens": tokens,
    }


def _dispatch_planner(cfg: dict[str, Any], job: dict[str, Any], ctx: SprintContext) -> dict[str, Any]:
    """One deep-thinking turn, then the actions are written before the lease ends."""
    from . import runner as runner_mod

    ctx.step("deep thinking round", tool_call=True)
    report = runner_mod.run_agent(
        cfg,
        str(job.get("agent") or "architect"),
        str(job.get("task") or "design_review"),
        prompt_for(job, cfg),
    )
    tokens = int(report.get("tokens_total") or 0)
    if tokens:
        ctx.add_tokens(tokens)
    if not report.get("ok"):
        return {
            "outcome": "blocked",
            "reason": str(report.get("reason") or "the planning model returned no answer"),
            "tokens": tokens,
        }
    text = str(report.get("text") or "")
    plan = initiative_mod.record_plan(
        cfg,
        text,
        goals_file=goals_mod.load(cfg),
        fallback_goal=str(job.get("goal") or ""),
    )
    ctx.step("actions recorded")
    fresh_ids = set(plan.get("accepted") or [])
    accepted = [item for item in plan.get("actions") or [] if item.get("id") in fresh_ids]
    if not accepted:
        if plan.get("duplicates"):
            return {
                "outcome": "needs_owner",
                "owner_item": False,
                "title": "Planning round found no new action",
                "detail": "The proposed actions are already on the list.",
                "reason": "",
                "tokens": tokens,
            }
        if plan.get("empty"):
            return {
                "outcome": "needs_owner",
                "owner_item": False,
                "title": "Planning round found no new action",
                "detail": "The model returned an empty action list.",
                "reason": "",
                "tokens": tokens,
            }
        return {
            "outcome": "needs_owner",
            "owner_item": True,
            "title": "Planning round needs a review",
            "detail": text or str(plan.get("reason") or "no action could be validated"),
            "reason": str(plan.get("reason") or ""),
            "tokens": tokens,
        }
    titles = "; ".join(str(item.get("title") or item.get("id") or "") for item in accepted[:5])
    return {
        "outcome": "needs_owner",
        "owner_item": False,
        "title": "Planning round recorded actions",
        "detail": f"Recorded {len(accepted)} action(s): {titles}",
        "reason": "",
        "tokens": tokens,
    }


# --------------------------------------------------------------------------
# The sprint
# --------------------------------------------------------------------------
def stop_requested(cfg: dict[str, Any]) -> bool:
    return config_mod.data_dir(cfg).joinpath("STOP").exists()


def skip_requested(cfg: dict[str, Any]) -> bool:
    return queue_mod.journal_path(cfg).parent.joinpath(SKIP_NAME).exists()


def clear_skip(cfg: dict[str, Any]) -> None:
    try:
        queue_mod.journal_path(cfg).parent.joinpath(SKIP_NAME).unlink()
    except OSError:
        pass


def sprint_cooldown_s(cfg: dict[str, Any]) -> float:
    return float(
        config_mod.get(cfg, "daemon", "sprint_cooldown_s", default=DEFAULT_SPRINT_COOLDOWN_S)
    )


# Words in a blocked run's reason that mean a guard stopped it, which the eye
# shows as alert; any other failure is concerned.
_ALERT_WORDS = ("thermal", "budget", "gpu minutes", "at or above", "allowlist", "sandbox", "policy")
# An owner or an interactive session stopped the run: not a failure at all.
_OWNER_STOPS = ("preempted", "skipped", "stopped")


def _eye_outcome(kind: str, why: str, stop: str, *, refused: bool, committed: bool) -> str:
    """The daemon's mood for a sprint that ran: pleased, concerned or alert."""
    if stop in _OWNER_STOPS:
        return "idle"
    if stop or refused or any(word in why.lower() for word in _ALERT_WORDS):
        return "alert"  # a budget abort, a sandbox refusal or a hot card
    if kind == "blocked" or (kind == "branch" and not committed):
        return "concerned"
    return "pleased"


def run_sprint(
    cfg: dict[str, Any],
    job: dict[str, Any],
    *,
    dispatch: Callable[[dict[str, Any], dict[str, Any], SprintContext], dict[str, Any]] | None = None,
    now: datetime | None = None,
    journal_path_override: str | os.PathLike[str] | None = None,
    run_path_override: str | os.PathLike[str] | None = None,
    checkpoint_override: str | os.PathLike[str] | None = None,
    presence_check: Callable[..., dict[str, Any]] | None = None,
    sample: budget_mod.GpuSample | None = None,
    sample_seconds: float | None = None,
    sampler: Callable[[], budget_mod.GpuSample] | None = None,
    record_sample: Callable[..., dict[str, Any]] | None = None,
    monitor: bool | None = None,
    unload: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run one job under every guard, and always leave a record."""
    moment = now or datetime.now(UTC)
    run_id = moment.strftime("%Y%m%d-%H%M%S")
    owner = f"sprint:{run_id}"
    budget = sprint_budget(cfg)
    ctx = SprintContext(cfg=cfg, run_id=run_id, budget=budget)
    outcome: str = "blocked"
    reason = ""
    detail = ""
    branch = ""
    commit = ""
    tokens = 0
    started_at = moment.isoformat()
    working = False  # the eye has been told this sprint is working
    eye_final = ""
    interval = float(
        sample_seconds
        if sample_seconds is not None
        else config_mod.get(
            cfg, "daemon", "sprint", "gpu_sample_s", default=budget_mod.SAMPLE_SECONDS
        )
    )
    watch = (
        _SprintMonitor(
            cfg=cfg,
            ctx=ctx,
            job=job,
            run_path=Path(run_path_override) if run_path_override else telemetry_mod.run_path(cfg),
            interval=max(0.01, interval),
            sampler=sampler or budget_mod.sample_gpu,
            record=record_sample or budget_mod.record_sample,
            started_at=started_at,
        )
        if ((sample is None) if monitor is None else bool(monitor))
        else None
    )

    def finish(
        kind: str,
        why: str,
        *,
        text: str = "",
        files: list[str] | None = None,
        owner_item: bool = True,
        stop: str = "",
    ) -> dict[str, Any]:
        nonlocal outcome, reason, detail, branch, commit, eye_final
        refused = False
        if watch is not None:
            watch.stop()
        outcome, reason = kind, why
        detail = text
        owner_id = ""
        if kind == "needs_owner" and owner_item:
            try:
                queued = needs_owner_mod.record(
                    cfg,
                    title=f"Proposal: {job.get('title') or job.get('id') or 'sprint'}",
                    detail=text or why,
                    kind="sprint_proposal",
                    source=str(job.get("id") or ""),
                )
                owner_id = str((queued.get("item") or {}).get("id") or "")
            except OSError:
                # A full disk must not turn a completed sprint into a crash. The
                # journal still records the outcome; the owner item is missing.
                owner_id = ""
        if files:
            # A worktree is gigabytes and dependency caches are worse. Retention
            # runs before creation, so the daemon cannot fill the disk by sprinting.
            prune_worktrees(cfg)
            created = create_worktree(cfg, run_id)
            if created["ok"]:
                committed = commit_worktree(
                    cfg,
                    created["path"],
                    files,
                    title=str(job.get("title") or job.get("id") or "sprint"),
                    run_id=run_id,
                )
                commit = str(committed.get("commit") or "")
                branch = created["branch"] if committed.get("ok") else ""
                refused = bool(committed.get("refused"))
        if working:
            eye_final = _eye_outcome(kind, why, stop, refused=refused, committed=bool(commit))
        record = {
            "at": (now or datetime.now(UTC)).isoformat(),
            "sprint": run_id,
            "job": job.get("id"),
            "kind": job.get("kind"),
            "outcome": kind,
            "ok": kind != "blocked",
            "reason": why,
            "branch": branch,
            "commit": commit,
            "task_title": job.get("title"),
            "goal": job.get("goal"),
            "owner_item": owner_id or None,
            "tokens": tokens,
            "budget": ctx.snapshot(),
        }
        journal(cfg, record, path=journal_path_override)
        target = Path(run_path_override) if run_path_override else telemetry_mod.run_path(cfg)
        _atomic_json(
            target,
            {
                "status": kind,
                "sprint_id": run_id,
                "task_title": job.get("title"),
                "why_chosen": job.get("eligibility") or job.get("goal") or "hygiene",
                "branch": branch,
                "step": ctx.step_label,
                "started_at": started_at,
                "finished_at": datetime.now(UTC).isoformat(),
                "heartbeat_at": datetime.now(UTC).isoformat(),
                "artifacts": [],
                "budget": ctx.snapshot(),
            },
        )
        return {
            "ok": kind != "blocked",
            "run_id": run_id,
            "outcome": kind,
            "reason": why,
            "detail": detail,
            "branch": branch,
            "commit": commit,
            "owner_item": owner_id or None,
            "tokens": tokens,
            "budget": ctx.snapshot(),
        }

    # 1. Is this allowed to run at all?
    goals_file = goals_mod.load(cfg)
    verdict = goals_mod.eligibility(job, goals_file)
    if not verdict["eligible"]:
        return finish("blocked", f"not eligible: {verdict['reason']}")
    if stop_requested(cfg):
        return finish("blocked", "the STOP file is present")
    if skip_requested(cfg):
        clear_skip(cfg)
        return finish("blocked", "an owner asked to skip the sprint")
    if job.get("kind") == "planning_round":
        # Planning has its own switch. A fresh clone must not spend the card
        # because the daemon was enabled, but an empty action list is exactly
        # the case the owner asked a bounded thinking round to handle.
        if not planning_enabled(cfg):
            return finish("blocked", "daemon.planning_enabled is false")
    elif not config_mod.get(cfg, "daemon", "sprints_enabled", default=False):
        # The machinery is reachable by `sprint --next` and by the tests, but a
        # fresh clone must not spend the card because a unit was enabled.
        return finish("blocked", "daemon.sprints_enabled is false")

    # 2. Is the machine available?
    probe = (presence_check or presence)(cfg=cfg)
    if probe.get("busy"):
        return finish("blocked", f"desk busy: {probe.get('reason')}")
    reading = sample if sample is not None else budget_mod.sample_gpu()
    abort_c = float(config_mod.get(cfg, "daemon", "gpu_abort_c", default=78.0))
    hot = reading.temp_c is not None and reading.temp_c >= abort_c
    if hot:
        # A card at the abort ceiling is the eye's thermal alert. Merely warmer
        # than the start ceiling, or a spent budget before any work, is the
        # daemon waiting, not an alarm.
        eye_publish.report("daemon", "alert")
    allowed, why = budget_mod.may_spend_gpu(cfg, reading)
    if not allowed:
        return finish("blocked", why)
    if hot:
        return finish(
            "blocked",
            f"gpu at {reading.temp_c:.0f}C is at or above the {abort_c:.0f}C abort ceiling",
        )
    start_minutes = budget_mod.spent_minutes(
        budget_mod.load_state(cfg), budget_mod.local_day(cfg)
    )

    # 3. The lease.
    lease_target = lease_path(cfg)
    held = acquire(
        lease_target,
        owner,
        ttl_s=float(config_mod.get(cfg, "daemon", "lease_ttl_s", default=120)),
        now=moment,
    )
    if not held["ok"]:
        return finish("blocked", str(held.get("reason") or "gpu lease is held"))
    lease_token = str(held.get("token") or "")
    ctx.lease_path = lease_target
    ctx.lease_owner = owner
    ctx.lease_ttl_s = float(config_mod.get(cfg, "daemon", "lease_ttl_s", default=120))

    _atomic_json(
        checkpoint_path(cfg, checkpoint_override),
        {
            "run_id": run_id,
            "job": job,
            "outcome": "running",
            "started_at": started_at,
            "step": ctx.step_label,
            "budget": ctx.snapshot(),
        },
    )
    write_heartbeat(
        cfg, ctx, job=job, started_at=started_at, run_path=run_path_override
    )
    if watch is not None:
        watch.start()
    eye_publish.report("daemon", "working")
    working = True

    worker = dispatch or (
        _dispatch_planner if job.get("kind") == "planning_round" else _dispatch_runner
    )
    try:
        # Inside the guard: a takeover between `acquire` and here is a blocked
        # outcome, not a traceback out of the runner.
        ctx.check()
        result = worker(cfg, job, ctx)
        tokens = int(result.get("tokens") or ctx.tokens or 0)
        kind = str(result.get("outcome") or "needs_owner")
        if kind not in ("needs_owner", "branch", "blocked"):
            kind = "blocked"
        return finish(
            kind,
            str(result.get("reason") or ""),
            text=str(result.get("detail") or ""),
            files=list(result.get("files") or []) if kind == "branch" else None,
            owner_item=bool(result.get("owner_item", True)),
        )
    except SprintAborted as exc:
        _atomic_json(
            checkpoint_path(cfg, checkpoint_override),
            {
                "run_id": run_id,
                "job": job,
                "outcome": exc.kind,
                "reason": exc.reason,
                "started_at": started_at,
                "step": ctx.step_label,
                "budget": ctx.snapshot(),
            },
        )
        if exc.kind == "skipped":
            # The request was for this sprint; left in place it cancels the next.
            clear_skip(cfg)
        return finish("blocked", exc.reason, stop=exc.kind)
    except Exception as exc:  # noqa: BLE001 - a sprint must never crash the daemon
        return finish("blocked", f"{type(exc).__name__}: {exc}")
    finally:
        if watch is not None:
            watch.stop()
        # The unload is the preemption, so it is only ours to perform while we
        # still hold the lease. After an interactive takeover the card belongs to
        # that session; unloading its model would be the bug, not the cleanup.
        still_ours = release(lease_target, owner, token=lease_token)
        if still_ours:
            (unload or unload_model)(cfg)
        else:
            journal(
                cfg,
                {
                    "at": datetime.now(UTC).isoformat(),
                    "kind": "sprint",
                    "sprint": run_id,
                    "event": "unload_skipped",
                    "reason": "the gpu lease is no longer ours",
                },
                path=journal_path_override,
            )
        final = sample if sample is not None else (sampler or budget_mod.sample_gpu)()
        record = (record_sample or budget_mod.record_sample)(cfg, sample=final)
        ctx.gpu_minutes = float(record.get("minutes") or ctx.gpu_minutes)
        # This run's own measured increment, not the day's total, is what the
        # next queue build may use to rank this job. A blocked run before the
        # lease never reaches here and records no cost.
        job_minutes = max(0.0, float(record.get("minutes") or 0.0) - start_minutes)
        budget_mod.record_job_cost(cfg, str(job.get("id") or ""), job_minutes)
        # pleased and concerned lapse to idle on the board by themselves.
        eye_publish.report("daemon", eye_final or "concerned")


def _planning_job(goals_file: goals_mod.GoalsFile) -> dict[str, Any]:
    """The empty-list job: one bounded round to find the next actions."""
    goal = autonomy_mod.pick_goal(goals_file.goals) or max(
        goals_file.goals, key=lambda item: item.weight
    )
    return {
        "id": "plan:next",
        "kind": "planning_round",
        "class": queue_mod.PREPARE,
        "title": "Deep thinking round: what should Faraday do next?",
        "value": 4.0,
        "age_hours": None,
        "score": 4.0,
        "payload": {"planning": True, "facet": autonomy_mod.facet_of(goal)},
        "tier": queue_mod.TIER_CAPABILITY,
        "source": "planning",
        "hygiene": "",
        "goal": goal.id,
        "needs_model": True,
        "agent": "architect",
        "task": "design_review",
        "detail": (
            "The deterministic action list is empty. Run one bounded deep-thinking "
            "round over the primary objectives and record at most three concrete "
            "actions. Prefer work Faraday can complete without the owner; anything "
            "else is one proposed decision."
        ),
    }


def candidate_jobs(
    cfg: dict[str, Any], *, now: datetime | None = None, focus: str = ""
) -> dict[str, Any]:
    """The eligible, model-needing top of the queue. Read-only."""
    goals_file = goals_mod.load(cfg)
    # The goals file must reach candidates, or the goal jobs it creates never
    # exist at all and the sprint has nothing of the owner's to work on.
    jobs = queue_mod.candidates(cfg, now=now, goals_file=goals_file)
    annotated = queue_mod.rank_jobs(jobs, goals_file, cfg)
    sprints_on = bool(config_mod.get(cfg, "daemon", "sprints_enabled", default=False))
    # A model job is only runnable when the owner has armed sprints. Otherwise it
    # is visible on the queue but cannot be the reason planning never starts.
    runnable = [
        job
        for job in annotated
        if job["eligible"] and job.get("needs_model") and sprints_on
    ]
    planning: dict[str, Any] | None = None
    if not runnable and planning_enabled(cfg) and goals_file.goals:
        # An empty action list is the only time a model is asked what work should
        # exist. It creates actions; it never re-ranks work that already exists.
        runnable_now = [
            job
            for job in annotated
            if job["eligible"]
            and job["class"] != queue_mod.ACT
            and (not job.get("needs_model") or sprints_on)
        ]
        if (
            not runnable_now
            and not needs_owner_mod.open_items(cfg)
            # Only actions that can still become jobs count. An action whose
            # goal was removed from the goals file must not block planning
            # forever; it is orphaned, not pending work.
            and not initiative_mod.jobs(cfg, goals_file)
        ):
            planning = goals_mod.annotate([_planning_job(goals_file)], goals_file)[0]
            planning["score"] = 4.0
            annotated.append(planning)
            runnable.append(planning)
    runnable.sort(key=lambda job: queue_mod.sort_key(job, focus))
    return {
        "ok": True,
        "goals_mode": goals_file.mode,
        "top": runnable[0] if runnable else None,
        "eligible": sum(1 for job in annotated if job["eligible"]),
        "ineligible": sum(1 for job in annotated if not job["eligible"]),
        "waiting": [job.get("id") for job in annotated if not job["eligible"]][:10],
        "planning": planning is not None,
    }


def run_supervised(
    cfg: dict[str, Any],
    job: dict[str, Any],
    *,
    now: datetime | None = None,
    config_path: str | os.PathLike[str] | None = None,
    launcher: Callable[[list[str], float, Path], dict[str, Any]] | None = None,
    journal_path_override: str | os.PathLike[str] | None = None,
    run_path_override: str | os.PathLike[str] | None = None,
    checkpoint_override: str | os.PathLike[str] | None = None,
    presence_check: Callable[..., dict[str, Any]] | None = None,
    sample: budget_mod.GpuSample | None = None,
    dispatch: Callable[[dict[str, Any], dict[str, Any], SprintContext], dict[str, Any]] | None = None,
    unload: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run a sprint behind a transient unit, or refuse when it cannot be built.

    `daemon.use_systemd_run: false` is the explicit in-process escape hatch. When
    it is true and `systemd-run` is missing, this refuses: falling back silently
    would be the exact failure the plan removed — a run nobody can stop as a tree.
    """
    moment = now or datetime.now(UTC)
    if not config_mod.get(cfg, "daemon", "use_systemd_run", default=True):
        return run_sprint(
            cfg,
            job,
            now=now,
            dispatch=dispatch,
            journal_path_override=journal_path_override,
            run_path_override=run_path_override,
            checkpoint_override=checkpoint_override,
            presence_check=presence_check,
            sample=sample,
            unload=unload,
        )
    if launcher is None and not shutil.which("systemd-run"):
        return _supervised_refusal(
            cfg,
            job,
            "systemd-run is not installed; a supervised sprint refuses rather than "
            "running unsupervised in-process",
            now=moment,
            journal_path_override=journal_path_override,
            run_path_override=run_path_override,
        )

    data = config_mod.data_dir(cfg)
    run_id = moment.strftime("%Y%m%d-%H%M%S")
    # Per run: a second launch (a manual `sprint --next`, or a restarted daemon
    # while the old unit lives on) must not unlink the first one's result.
    job_file = data / f"sprint_job-{run_id}.json"
    result_file = data / f"sprint_result-{run_id}.json"
    _atomic_json(job_file, job)
    with contextlib.suppress(OSError):
        result_file.unlink()
    try:
        return _run_unit(
            cfg,
            job,
            run_id=run_id,
            job_file=job_file,
            result_file=result_file,
            moment=moment,
            launcher=launcher,
            config_path=config_path,
            journal_path_override=journal_path_override,
            run_path_override=run_path_override,
        )
    finally:
        for leftover in (job_file, result_file):
            with contextlib.suppress(OSError):
                leftover.unlink()


def _run_unit(
    cfg: dict[str, Any],
    job: dict[str, Any],
    *,
    run_id: str,
    job_file: Path,
    result_file: Path,
    moment: datetime,
    launcher: Callable[..., dict[str, Any]] | None,
    config_path: str | os.PathLike[str] | None,
    journal_path_override: str | os.PathLike[str] | None,
    run_path_override: str | os.PathLike[str] | None,
) -> dict[str, Any]:
    """Launch the transient unit for one job file and read its result file."""
    unit = f"faraday-sprint-{run_id}"
    argv = [sys.executable, "-m", "faraday_ops"]
    source = str(config_path or cfg.get("_source_path") or "")
    if source and Path(source).is_file():
        argv += ["--config", source]
    argv += ["sprint", "--job-file", str(job_file), "--result", str(result_file)]
    command = transient_command(cfg, argv, unit=unit, env=_unit_env())
    wall_s = (
        float(config_mod.get(cfg, "daemon", "sprint", "max_wall_minutes", default=DEFAULT_WALL_MINUTES))
        * 60.0
        + 180.0
    )
    outcome = (launcher or _launch_unit)(command, wall_s, result_file)

    if not outcome.get("ok") and not result_file.is_file():
        detail = str(outcome.get("stderr") or outcome.get("reason") or "").strip()
        return _supervised_refusal(
            cfg,
            job,
            f"transient unit failed (rc={outcome.get('returncode')}): {detail[:300]}",
            now=moment,
            journal_path_override=journal_path_override,
            run_path_override=run_path_override,
        )
    try:
        parsed = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _supervised_refusal(
            cfg,
            job,
            f"transient unit exited without a readable result: {exc}",
            now=moment,
            journal_path_override=journal_path_override,
            run_path_override=run_path_override,
        )
    if not isinstance(parsed, dict):
        return _supervised_refusal(
            cfg,
            job,
            "transient unit wrote a result that is not an object",
            now=moment,
            journal_path_override=journal_path_override,
            run_path_override=run_path_override,
        )
    return parsed


def _unit_env() -> dict[str, str]:
    """The shell facts a child needs to obey the same gates the parent would."""
    keys = (
        "DISPLAY",
        "XDG_SESSION_ID",
        "FARADAY_DATA_DIR",
        "FARADAY_GOALS_FILE",
        "FARADAY_DB",
        "PATH",
    )
    return {key: os.environ[key] for key in keys if os.environ.get(key)}


def _launch_unit(
    command: list[str], timeout_s: float, result_path: Path
) -> dict[str, Any]:
    """Run `systemd-run --wait --pipe` and hand back its exit status and output."""
    unit = next(
        (part.split("=", 1)[1] for part in command if part.startswith("--unit=")), ""
    )
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout_s, check=False
        )
    except subprocess.TimeoutExpired as exc:
        # The wait timed out; stop the unit, or it would keep running with no
        # parent to read its result. Stopping the unit stops its whole tree.
        if unit:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    ["systemctl", "--user", "stop", unit], timeout=30, check=False
                )
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": f"timeout: {exc}"}
    except OSError as exc:
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": str(exc)}
    return {
        "ok": done.returncode == 0,
        "returncode": done.returncode,
        "stdout": (done.stdout or "")[-2000:],
        "stderr": (done.stderr or "")[-2000:],
    }


def _supervised_refusal(
    cfg: dict[str, Any],
    job: dict[str, Any],
    reason: str,
    *,
    now: datetime,
    journal_path_override: str | os.PathLike[str] | None = None,
    run_path_override: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """A launch that never became a run is still a recorded outcome."""
    run_id = now.strftime("%Y%m%d-%H%M%S")
    journal(
        cfg,
        {
            "at": now.isoformat(),
            "sprint": run_id,
            "job": job.get("id"),
            "kind": job.get("kind"),
            "outcome": "blocked",
            "ok": False,
            "reason": reason,
            "branch": "",
            "commit": "",
            "task_title": job.get("title"),
            "goal": job.get("goal"),
            "tokens": 0,
            "budget": {},
        },
        path=journal_path_override,
    )
    target = Path(run_path_override) if run_path_override else telemetry_mod.run_path(cfg)
    _atomic_json(
        target,
        {
            "status": "blocked",
            "sprint_id": run_id,
            "task_title": job.get("title"),
            "why_chosen": job.get("eligibility") or job.get("goal") or "hygiene",
            "branch": "",
            "step": "launching the transient unit",
            "started_at": now.isoformat(),
            "finished_at": now.isoformat(),
            "heartbeat_at": now.isoformat(),
            "artifacts": [],
            "budget": {},
        },
    )
    return {
        "ok": False,
        "run_id": run_id,
        "outcome": "blocked",
        "reason": reason,
        "detail": "",
        "branch": "",
        "commit": "",
        "tokens": 0,
        "budget": {},
    }


_IN_FLIGHT: dict[str, threading.Thread] = {}
_IN_FLIGHT_LOCK = threading.Lock()


def in_flight() -> list[str]:
    """Sprint threads this process has launched and not yet finished."""
    with _IN_FLIGHT_LOCK:
        return sorted(name for name, thread in _IN_FLIGHT.items() if thread.is_alive())


def _over_budget(
    cfg: dict[str, Any], duration_s: float, outcome: dict[str, Any] | None
) -> bool:
    """Did this run ask for a break? Overrun, or a budget/thermal refusal."""
    limit = float(
        config_mod.get(cfg, "daemon", "sprint", "max_wall_minutes", default=40) or 40
    ) * 60
    detail = " ".join(
        str((outcome or {}).get(key) or "") for key in ("reason", "status", "error")
    ).lower()
    return duration_s > limit or any(
        word in detail for word in ("gpu minutes", "thermal", "budget", "at or above")
    )


def _read_temp(reader: Callable[[], float | None] | None) -> float | None:
    """The card's temperature after a run, so autonomy's "hot" rest can fire."""
    try:
        return reader() if reader is not None else budget_mod.sample_gpu().temp_c
    except Exception:  # noqa: BLE001 - an unmeasured card is not a failed run
        return None


def maybe_run(
    cfg: dict[str, Any],
    state: dict[str, Any],
    *,
    now: datetime | None = None,
    runner: Callable[..., dict[str, Any]] | None = None,
    blocking: bool = True,
    temp_reader: Callable[[], float | None] | None = None,
) -> dict[str, Any]:
    """At most one sprint per cooldown, and never an `act` job.

    `blocking=False` is what the daemon heartbeat uses: `run_supervised` waits on
    `systemd-run --wait`, and waiting inside the loop would freeze pause, STOP and
    liveness for up to the sprint's wall clock. The transient unit is still
    supervised by systemd; only the Python caller returns early.
    """
    moment = now or datetime.now(UTC)
    if not planning_enabled(cfg) and not config_mod.get(
        cfg, "daemon", "sprints_enabled", default=False
    ):
        return {"ran": False, "reason": "daemon.planning_enabled and daemon.sprints_enabled are false"}
    plan = candidate_jobs(cfg, now=moment, focus=str(state.get("focus") or ""))
    job = plan["top"]
    if not job:
        return {"ran": False, "reason": "no eligible job needs a model", "plan": plan}
    # Quiet hours are the owner's local clock and hold every sprint, not only
    # planning rounds.
    window = autonomy_mod.quiet_now(cfg, moment)
    if window:
        return {"ran": False, "reason": f"quiet hours {window}", "plan": plan}
    if job.get("kind") == "planning_round":
        rest = autonomy_mod.gate(cfg, now=moment)
        if not rest["allowed"]:
            return {
                "ran": False,
                "reason": rest["reason"],
                "next_plan_at": rest.get("next_plan_at"),
                "plan": plan,
            }
    cooldown = planning_cooldown_s(cfg) if job.get("kind") == "planning_round" else sprint_cooldown_s(cfg)
    last = telemetry_mod.parse_stamp(state.get("last_sprint_at"))
    if last is not None and (moment - last).total_seconds() < cooldown:
        return {"ran": False, "reason": "planning cooldown" if job.get("kind") == "planning_round" else "sprint cooldown", "plan": plan}
    if blocking:
        started = time.monotonic()
        outcome = (runner or run_supervised)(cfg, job, now=moment)
        elapsed = time.monotonic() - started
        autonomy_mod.record_run(
            cfg,
            duration_s=elapsed,
            temp_c=_read_temp(temp_reader),
            over_budget=_over_budget(cfg, elapsed, outcome),
            now=datetime.now(UTC),
        )
        return {
            "ran": True,
            "job": job.get("id"),
            "planning": job.get("kind") == "planning_round",
            "outcome": outcome,
        }

    name = f"sprint:{job.get('id')}:{moment.strftime('%Y%m%d-%H%M%S')}"

    def launch() -> None:
        started = time.monotonic()
        outcome: dict[str, Any] | None = None
        try:
            outcome = (runner or run_supervised)(cfg, job, now=moment)
        except Exception as exc:  # noqa: BLE001 - a thread must journal, not vanish
            journal(
                cfg,
                {
                    "at": datetime.now(UTC).isoformat(),
                    "kind": "sprint",
                    "job": job.get("id"),
                    "event": "launch_error",
                    "reason": f"{type(exc).__name__}: {exc}",
                },
            )
        finally:
            elapsed = time.monotonic() - started
            try:
                autonomy_mod.record_run(
                    cfg,
                    duration_s=elapsed,
                    temp_c=_read_temp(temp_reader),
                    over_budget=_over_budget(cfg, elapsed, outcome),
                    now=datetime.now(UTC),
                )
            except OSError:
                pass
            with _IN_FLIGHT_LOCK:
                _IN_FLIGHT.pop(name, None)

    with _IN_FLIGHT_LOCK:
        if any(thread.is_alive() for thread in _IN_FLIGHT.values()):
            return {"ran": False, "reason": "a sprint is already in flight"}
        thread = threading.Thread(target=launch, name=name, daemon=True)
        _IN_FLIGHT[name] = thread
        thread.start()
    return {
        "ran": True,
        "job": job.get("id"),
        "planning": job.get("kind") == "planning_round",
        "launched": True,
        "unit": name,
    }

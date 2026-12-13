"""Sprint budget, context, worktree management, model unload and heartbeat."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import budget as budget_mod
from . import config as config_mod
from . import telemetry as telemetry_mod
from . import work_queue as queue_mod
from .sprint_lease import SprintAborted, may_write, read_lease

DEFAULT_WALL_MINUTES = 40.0
DEFAULT_TOOL_CALLS = 25
DEFAULT_GATE_RUNS = 10
DEFAULT_TOKENS = 60_000
DEFAULT_SPRINT_COOLDOWN_S = 900.0
DEFAULT_PLANNING_COOLDOWN_S = 3600.0
CHECKPOINT_NAME = "sprint_checkpoint.json"
SKIP_NAME = "skip.request"
SPRINT_BRANCH_PREFIX = "faraday/auto-"


def _sprint_mod() -> Any:
    return sys.modules.get("faraday_ops.sprint")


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
    bmod = getattr(_sprint_mod(), "budget_mod", budget_mod)
    node = config_mod.get(cfg, "daemon", "sprint", default={}) or {}
    return SprintBudget(
        wall_seconds=float(node.get("max_wall_minutes", DEFAULT_WALL_MINUTES)) * 60.0,
        max_tool_calls=int(node.get("max_tool_calls", DEFAULT_TOOL_CALLS)),
        max_gate_runs=int(node.get("max_gate_runs", DEFAULT_GATE_RUNS)),
        max_tokens=int(node.get("max_tokens", DEFAULT_TOKENS)),
        max_gpu_minutes=bmod.daily_cap(cfg),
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
def worktree_root(cfg: dict[str, Any]) -> Path:
    """Sprints keep their own root: self-build and the owner share `.worktrees/`."""
    configured = config_mod.get(
        cfg, "daemon", "sprint", "worktree_root", default=".worktrees/sprint"
    )
    return config_mod.REPO_ROOT / str(configured)


def _worktree_branches() -> dict[str, str]:
    """Resolved worktree path -> branch name, from `git worktree list`."""
    git_fn = getattr(_sprint_mod(), "git", git)
    listed = git_fn(["worktree", "list", "--porcelain"])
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
    facade = _sprint_mod()
    wt_root_fn = getattr(facade, "worktree_root", worktree_root)
    git_fn = getattr(facade, "git", git)
    root = wt_root_fn(cfg)
    root.mkdir(parents=True, exist_ok=True)
    path = root / run_id
    branch = f"{SPRINT_BRANCH_PREFIX}{run_id}"
    outcome = git_fn(["worktree", "add", str(path), "-b", branch])
    if not outcome["ok"]:
        return {"ok": False, "reason": outcome["reason"], "path": str(path), "branch": branch}
    return {"ok": True, "reason": "", "path": str(path), "branch": branch}


def commit_worktree(
    cfg: dict[str, Any], worktree: str | os.PathLike[str], files: list[str], *, title: str, run_id: str
) -> dict[str, Any]:
    """Commit inside the worktree only. Never push, never touch main."""
    facade = _sprint_mod()
    may_write_fn = getattr(facade, "may_write", may_write)
    git_fn = getattr(facade, "git", git)
    allowed: list[str] = []
    refused: list[dict[str, str]] = []
    for name in files:
        okay, why = may_write_fn(cfg, name)
        (allowed if okay else refused).append(name if okay else {"path": name, "reason": why})
    if refused:
        return {"ok": False, "reason": "refused by the allowlist", "refused": refused, "commit": None}
    if not allowed:
        return {"ok": False, "reason": "nothing to commit", "refused": [], "commit": None}
    added = git_fn(["add", "--", *allowed], cwd=worktree)
    if not added["ok"]:
        return {"ok": False, "reason": added["reason"], "refused": [], "commit": None}
    message = f"{title}\n\nSprint {run_id}. Unverified until the gate and a human pass it."
    committed = git_fn(["commit", "-m", message], cwd=worktree)
    if not committed["ok"]:
        return {"ok": False, "reason": committed["reason"], "refused": [], "commit": None}
    head = git_fn(["rev-parse", "--short", "HEAD"], cwd=worktree)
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
    facade = _sprint_mod()
    wt_root_fn = getattr(facade, "worktree_root", worktree_root)
    git_fn = getattr(facade, "git", git)
    node = config_mod.get(cfg, "daemon", "sprint", default={}) or {}
    retain = int(node.get("keep_worktrees", 3) if keep is None else keep)
    max_days = float(
        node.get("worktree_max_age_days", 7) if older_than_days is None else older_than_days
    )
    root = wt_root_fn(cfg)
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
        outcome = git_fn(["worktree", "remove", "--force", str(entry)])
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

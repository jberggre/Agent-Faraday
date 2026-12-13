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

import shutil  # noqa: F401 - tests patch sprint.shutil
import subprocess  # noqa: F401 - re-export
import sys  # noqa: F401 - re-export

from . import autonomy as autonomy_mod  # noqa: F401 - tests patch sprint.autonomy_mod
from . import budget as budget_mod  # noqa: F401 - tests patch sprint.budget_mod
from . import config as config_mod  # noqa: F401
from . import eye_publish  # noqa: F401
from . import goals as goals_mod  # noqa: F401
from . import initiative as initiative_mod  # noqa: F401
from . import journal as journal_mod  # noqa: F401
from . import needs_owner as needs_owner_mod  # noqa: F401
from . import plugin_api
from . import telemetry as telemetry_mod  # noqa: F401
from . import work_queue as queue_mod  # noqa: F401
from .sprint_context import (  # noqa: F401
    CHECKPOINT_NAME,
    DEFAULT_GATE_RUNS,
    DEFAULT_PLANNING_COOLDOWN_S,
    DEFAULT_SPRINT_COOLDOWN_S,
    DEFAULT_TOKENS,
    DEFAULT_TOOL_CALLS,
    DEFAULT_WALL_MINUTES,
    SKIP_NAME,
    SPRINT_BRANCH_PREFIX,
    SprintBudget,
    SprintContext,
    _atomic_json,
    _post,
    _worktree_branches,
    checkpoint_path,
    commit_worktree,
    create_worktree,
    git,
    prune_worktrees,
    sprint_budget,
    transient_command,
    unload_model,
    worktree_root,
    write_heartbeat,
)
from .sprint_lease import (  # noqa: F401
    DEFAULT_LEASE,
    INTERACTIVE,
    PROTECTED,
    SprintAborted,
    _expiry,
    _idle_ms,
    _is_front,
    _lease_guard,
    acquire,
    fcntl,
    front_held,
    idle_ms,
    lease_held_by_interactive,
    lease_path,
    may_write,
    presence,
    protected_reason,
    read_lease,
    release,
    write_lease,
)
from .sprint_planner import (  # noqa: F401
    _SprintMonitor,
    _dispatch_planner,
    _dispatch_runner,
    _planning_prompt,
    _recent_journal,
    clear_skip,
    journal,
    planning_cooldown_s,
    planning_enabled,
    prompt_for,
    skip_requested,
    sprint_cooldown_s,
    stop_requested,
)
from .sprint_runner import (  # noqa: F401
    _ALERT_WORDS,
    _IN_FLIGHT,
    _IN_FLIGHT_LOCK,
    _OWNER_STOPS,
    _eye_outcome,
    _launch_unit,
    _over_budget,
    _planning_job,
    _read_temp,
    _run_unit,
    _supervised_refusal,
    _unit_env,
    candidate_jobs,
    in_flight,
    maybe_run,
    run_sprint,
    run_supervised,
)

# Resolved lazily so importing this module does not load plugins. Tests may
# monkeypatch `sprint.research_mod` directly.
research_mod = None


def _research():
    if research_mod is not None:
        return research_mod
    return next(iter(plugin_api.active().research_backends.values()), None)

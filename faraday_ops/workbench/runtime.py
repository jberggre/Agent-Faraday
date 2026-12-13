"""A bounded, visible agent run loop for the owner workbench.

One worker thread owns one run. Every model turn spends a step and wall-clock
budget. Read tools run immediately; every write, shell and network tool first
persists an approval and waits for the owner. The worker only executes after
that approval is granted, and a refusal/expiry/cancel never reaches the tool.
"""

from __future__ import annotations

import contextlib
import os
import threading
import time  # noqa: F401 - tests patch runtime.time.monotonic
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import budget as budget_mod
from .. import compact as compact_mod  # noqa: F401 - re-export
from .. import config as config_mod
from .. import connectors as connectors_mod  # noqa: F401 - re-export
from .. import context_glue  # noqa: F401 - re-export
from .. import eye_publish  # noqa: F401 - re-export
from .. import paths
from .. import seats  # noqa: F401 - tests patch runtime.seats
from .. import session as session_mod  # noqa: F401 - re-export
from .. import sprint as sprint_mod
from . import catalogue  # noqa: F401 - re-export
from . import claims as claims_mod  # noqa: F401 - re-export
from . import context as context_mod  # noqa: F401 - tests patch runtime.context_mod
from . import convtree  # noqa: F401 - re-export
from . import made as made_mod  # noqa: F401 - re-export
from . import pace as pace_mod  # noqa: F401 - re-export
from . import planned as planned_mod  # noqa: F401 - re-export
from . import promises  # noqa: F401 - re-export
from . import rules as rules_mod  # noqa: F401 - re-export
from . import toolrepair  # noqa: F401 - re-export
from . import trust as trust_mod  # noqa: F401 - re-export
from . import until as until_mod  # noqa: F401 - re-export
from . import unused as unused_mod  # noqa: F401 - re-export
from .checkpoint import CheckpointStore
from .errors import WorkbenchError  # noqa: F401 - re-export
from .events import EventBus
from .model import (  # noqa: F401 - re-export
    ModelCancelled,
    ModelError,
    ModelReply,
    _is_hosted,
    build_model,
    effective_spec,
    resolve_api_key,
)
from .reasoning import strip_reasoning  # noqa: F401 - re-export
from .runtime_approvals import _ApprovalsMixin
from .runtime_budget import _BudgetMixin, _GpuBudgetMonitor  # noqa: F401
from .runtime_controls import _ControlsMixin
from .runtime_launch import _LaunchMixin
from .runtime_tooling import _ToolingMixin, _summarise_dropped  # noqa: F401
from .runtime_types import (  # noqa: F401 - re-exports
    ALLOWED_EFFORTS,
    ALLOWED_PERMS,
    BUILD_NUDGE,
    BUILD_RULE,
    COMPLETION_NUDGES,
    EXPLORE_LIMIT,
    HANDOFF_TOOLS,
    HISTORY_MAX_CHARS,
    HISTORY_MAX_MESSAGE_CHARS,
    HISTORY_MAX_MESSAGES,
    HISTORY_MAX_VERBATIM_CHARS,
    HISTORY_SUMMARY_CHARS,
    HOW_TO_RULE,
    LOOK_ASK,
    LOOP_STOP,
    LOOP_WARN,
    MAX_OWNER_TEXT,
    MAX_PAUSE_S,
    MAX_QUESTIONS,
    MAX_STEERS,
    MAX_YIELDS,
    PROGRESS_TOOLS,
    REPEAT_MIN_OUTCOME,
    REWRITE_LIMIT,
    TERMINAL_EVENTS,
    WRITE_TOOLS,
    _ALERT_REASONS,
    _PENDING_LEASE,
    _SERVICE_RULES,
    RunRequest,
    _Control,
    _approved_plan,
    _bounded_history,
    _effective_model,
    _only_a_service,
    _passed_over_local,
    _tried,
    _user_profile_context,
    ends_by_asking,
    made_progress,
)
from .runtime_worker import _WorkerMixin
from .store import StoreError, WorkbenchStore, _now  # noqa: F401
from .tools import ToolContext, ToolRegistry, vision_enabled  # noqa: F401


class AgentRuntime(
    _LaunchMixin,
    _WorkerMixin,
    _ApprovalsMixin,
    _BudgetMixin,
    _ControlsMixin,
    _ToolingMixin,
):
    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        store: WorkbenchStore | None = None,
        bus: EventBus | None = None,
        registry_factory=None,
        model_factory=None,
        mcp=None,
        max_steps: int | None = None,
        runtime_s: float | None = None,
        approval_timeout_s: float | None = None,
        owner_wait_s: float | None = None,
        gpu_sampler: Callable[[], budget_mod.GpuSample] | None = None,
        gpu_record: Callable[..., dict[str, Any]] | None = None,
        gpu_sample_s: float | None = None,
        budget_path: str | os.PathLike[str] | None = None,
        gate_verifier=None,
    ) -> None:
        self.cfg = cfg
        self.gate_verifier = gate_verifier
        self.store = store or WorkbenchStore()
        self.store.migrate()
        self.bus = bus or EventBus(self.store)
        self.registry_factory = registry_factory or ToolRegistry
        # The configured provider (Ollama by default, or any OpenAI-compatible
        # server), with its fallbacks.
        self.model_factory = model_factory or build_model
        self.mcp = mcp
        section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
        # A coding task reads, searches, edits, tests and retries: twelve steps
        # and two minutes ended most of them half done. The GPU, thermal and
        # daily budget gates are what bound the spend, not a tiny step cap.
        self.max_steps = max(1, int(max_steps or section.get("max_steps", 60)))
        self.runtime_s = max(0.01, float(runtime_s or section.get("runtime_s", 1800.0)))
        self._modes = section.get("modes") if isinstance(section.get("modes"), dict) else {}
        self.approval_timeout_s = max(
            0.1, float(approval_timeout_s or section.get("approval_timeout_s", 120.0))
        )
        # How long a run the owner started in the App waits for an answer before it gives up.
        self.owner_wait_s = max(
            0.1, float(owner_wait_s or section.get("owner_wait_s", 4 * 3600.0))
        )
        self.tool_timeout_s = max(1.0, float(section.get("tool_timeout_s", 60.0)))
        self.max_output = max(1000, int(section.get("max_output", 16_000)))
        self.gpu_sampler = gpu_sampler or budget_mod.sample_gpu
        self.gpu_record = gpu_record or budget_mod.record_sample
        configured_sample_s = config_mod.get(
            cfg, "daemon", "sprint", "gpu_sample_s", default=budget_mod.SAMPLE_SECONDS
        )
        self.gpu_sample_s = max(0.01, float(gpu_sample_s or configured_sample_s))
        self._budget_path = (
            Path(budget_path).expanduser()
            if budget_path is not None
            else budget_mod.state_path(cfg)
        )
        self._controls: dict[str, _Control] = {}
        self._workspaces: set[str] = set()
        self._lock = threading.RLock()
        configured_lease = config_mod.get(cfg, "daemon", "lease_file")
        self._gpu_lease_path = (
            sprint_mod.lease_path(cfg)
            if configured_lease
            else paths.home() / "gpu.lease"
        )
        self._gpu_token: str | None = None
        # Sessions that have had a private turn in this process (the store covers earlier ones).
        self._private_sessions: set[str] = set()
        # Checkpoint store for pre-write snapshots (disabled when config says so).
        _cp_cfg = config_mod.get(cfg, "workbench", "checkpoints", default={})
        _cp_enabled = _cp_cfg.get("enabled", True) if isinstance(_cp_cfg, dict) else True  # a malformed value means the default
        if _cp_enabled:
            self._checkpoint_store: CheckpointStore | None = CheckpointStore(
                paths.home() / "rollback"
            )
            # Prune old runs once at startup; never let a prune error kill the runtime.
            with contextlib.suppress(Exception):
                self._checkpoint_store.prune(older_than_days=14)
        else:
            self._checkpoint_store = None
        # A new process cannot own an in-flight run from an earlier one; make
        # that visible instead of leaving a ghost run "running" forever.
        self.store.reconcile_orphans(os.getpid())

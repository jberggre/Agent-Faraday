"""The provider table and offload's settings: policy, parallel runs and the log folder."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import helper_overrides as helper_overrides_mod

MODES = ("batch", "tty", "interactive")

HANDOFFS = ("brief", "paste")

# A proposer either returns a unified diff or the complete replacement content.
# Local models are much better at the latter; Faraday synthesizes the patch.
PROPOSALS = ("diff", "file")

STRATEGIES = ("race", "gather")

PROMPT_TOKEN = "{prompt}"

BRIEF_TOKEN = "{brief}"

INSTRUCTION_TOKEN = "{instruction}"

KNOWN_TASKS = ("implement", "review", "visual", "research", "mechanical", "integration")

DEFAULT_DONE_MARKER = "FARADAY_DONE"

DEFAULT_TIMEOUT_S = 300.0

DEFAULT_MAX_PROMPT_CHARS = 12_000

DEFAULT_COOLDOWN_S = 300.0

CANCEL_MODES = ("never", "read_only")

# How a review state is enforced: `flags` trusts the CLI's own flags to refuse
# edits and shell; `copy` runs against a throwaway copy of the workspace.
GUARDS = ("flags", "copy")


class OffloadError(RuntimeError):
    """The provider is unknown, interactive, misconfigured, or the cwd is out of bounds."""


def _compiles(pattern: Any) -> bool:
    try:
        re.compile(str(pattern))
    except re.error as exc:
        raise OffloadError(f"give_up_on pattern {pattern!r} is not valid: {exc}") from exc
    return bool(str(pattern))


@dataclass(frozen=True)
class ReviewState:
    """How one call is run when the task asks for a review, not an edit."""

    command: tuple[str, ...]
    guard: str
    timeout_s: float | None = None


@dataclass(frozen=True)
class Provider:
    """One configured CLI agent."""

    name: str
    mode: str
    command: tuple[str, ...]
    # "brief" hands over a Markdown file (the prompt is not on argv); "paste"
    # puts the prompt itself in the command, for a client that cannot read files.
    handoff: str = "paste"
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS
    probe_args: tuple[str, ...] = ("--version",)
    produces_code: bool = True
    env_allow: tuple[str, ...] = ()
    # Child variable -> key in the secrets file, for a CLI that only honours one
    # fixed variable name. Two Google accounts can then run as two providers.
    env_from: tuple[tuple[str, str], ...] = ()
    # Which vendor quota this provider spends. A fan-out uses one provider per
    # family by default: two accounts on one vendor share a limit and fail
    # together, so their agreement is worth less than two vendors converging.
    family: str = ""
    # What a task may require of this provider before it is routed at all:
    # `vision`, `code`, `write`, `tools`, `local`, `interactive`. Declared in
    # config rather than inferred from a family name, because the same vendor
    # ships a chat CLI and an editing CLI.
    capabilities: tuple[str, ...] = ()
    # What this provider is good and bad at, as task kinds (KNOWN_TASKS). A hint
    # that reorders routing for a task; it never removes a provider. Each claim
    # carries its evidence in `notes`, per the project's measured-claims rule.
    strengths: tuple[str, ...] = ()
    weak_at: tuple[str, ...] = ()
    # True only when the CLI provably cannot edit (e.g. `--approval-mode plan`).
    # A loser that cannot write may be cancelled the moment another answers.
    read_only: bool = False
    # Set when the provider's terms forbid being driven by another program. A blocked
    # provider is never launched, however it is reached.
    blocked_reason: str = ""
    # Local models have no vendor quota. Their runs neither spend nor are blocked
    # by max_runs_per_day, which exists for the free cloud CLIs.
    # True when the provider runs a model on this machine's GPU even though its `family` names a
    # vendor (family is the quota/diversity identity, not where it executes). Such a run takes the GPU
    # lease and is counted against the GPU budget, like `family: local`.
    local_gpu: bool = False
    counts_against_cap: bool = True
    optional: bool = False
    # "diff" asks for one unified diff; "file" asks for complete files, which
    # Faraday turns into a patch. Only the proposer uses this; reviews stay diff.
    proposal: str = "diff"
    # How to provision the CLI on a machine that does not have it yet. argv, not a
    # shell string, so `offload --install-missing` runs exactly what is written here.
    install: tuple[str, ...] = ()
    notes: str = ""
    # tty mode: how long to let the TUI paint before typing, how long a silent
    # pty may be before it counts as stalled, and what the agent prints when done.
    startup_s: float = 3.0
    idle_s: float = 90.0
    done_marker: str = DEFAULT_DONE_MARKER
    submit_suffix: str = "\r"
    exit_keys: str = "\x03"
    login_hint: str = ""
    tier: str = ""
    # Patterns in its stderr that mean it will never answer: some CLIs print that the account is
    # empty and then wait for it to refill (measured 2026-12-01: OpenCode, until our own timeout).
    give_up_on: tuple[str, ...] = ()
    json_stdout: str = ""
    usage_file_flag: str = ""
    zero_retention: bool = False
    # The argv used for a call in the review state. None when the provider has
    # no review block, so every shipped provider parses exactly as before.
    review: ReviewState | None = field(default=None)

    @property
    def binary(self) -> str:
        return self.command[0]

    # The adapter protocol's two operations. They delegate to the one router
    # implementation rather than growing a second probe or a second kill.
    def probe(self, cfg: dict[str, Any], *, timeout_s: float = 8.0) -> dict[str, Any]:
        from . import router as router_mod

        return router_mod.probe(cfg, self.name, timeout_s=timeout_s)

    def cancel(self, process: Any) -> bool:
        from . import router as router_mod

        return router_mod.cancel(process)


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
def _offload_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    node = config_mod.get(cfg, "offload", default={}) or {}
    if not isinstance(node, dict):
        raise OffloadError("offload config must be a mapping")
    return node


def enabled(cfg: dict[str, Any]) -> bool:
    return bool(_offload_cfg(cfg).get("enabled", True))


def _task_list(name: str, key: str, raw: Any) -> tuple[str, ...]:
    items = tuple(str(item).strip().lower() for item in (raw or []) if str(item).strip())
    unknown = [item for item in items if item not in KNOWN_TASKS]
    if unknown:
        raise OffloadError(
            f"provider {name}: {key} names unknown task {', '.join(unknown)} "
            f"(known: {', '.join(KNOWN_TASKS)})"
        )
    return items


def providers(cfg: dict[str, Any]) -> dict[str, Provider]:
    """Parse `offload.providers`. A batch command must contain `{prompt}`."""
    specs = _offload_cfg(cfg).get("providers") or []
    if not isinstance(specs, list):
        raise OffloadError("offload.providers must be a list")
    parsed: dict[str, Provider] = {}
    for spec in specs:
        if not isinstance(spec, dict):
            raise OffloadError("each offload provider must be a mapping")
        name = str(spec.get("name") or "").strip()
        if not name:
            raise OffloadError("an offload provider has no name")
        if name in parsed:
            raise OffloadError(f"offload provider '{name}' is declared twice")
        mode = str(spec.get("mode") or "batch").strip().lower()
        if mode not in MODES:
            raise OffloadError(f"provider {name}: mode must be one of {', '.join(MODES)}")
        command = tuple(str(part) for part in (spec.get("command") or ()))
        if not command:
            raise OffloadError(f"provider {name}: command is empty")
        handoff = str(spec.get("handoff") or "paste").strip().lower()
        if handoff not in HANDOFFS:
            raise OffloadError(f"provider {name}: handoff must be one of {', '.join(HANDOFFS)}")
        proposal = str(spec.get("proposal") or "diff").strip().lower()
        if proposal not in PROPOSALS:
            raise OffloadError(
                f"provider {name}: proposal must be one of {', '.join(PROPOSALS)}"
            )
        if mode == "batch" and not any(
            token in part
            for part in command
            for token in (PROMPT_TOKEN, BRIEF_TOKEN, INSTRUCTION_TOKEN)
        ):
            raise OffloadError(
                f"provider {name}: a batch command must contain {PROMPT_TOKEN}, "
                f"{BRIEF_TOKEN} or {INSTRUCTION_TOKEN}, otherwise the prompt is never sent"
            )
        review = _parse_review(name, spec.get("review"))
        env_from_spec = spec.get("env_from") or {}
        if not isinstance(env_from_spec, dict):
            raise OffloadError(
                f"provider {name}: env_from must be a mapping of child variable to secret key"
            )
        login_hint = spec.get("login_hint", "")
        if login_hint is None:
            login_hint = ""
        if not isinstance(login_hint, str):
            raise OffloadError(f"provider {name}: login_hint must be a string")
        probe = spec.get("probe")
        # A fix the owner confirmed on Dashboard -> System sits beside the config, not in it.
        command, blocked_reason = helper_overrides_mod.apply(
            name, command, str(spec.get("blocked_reason") or "").strip()[:300]
        )
        parsed[name] = Provider(
            name=name,
            mode=mode,
            command=command,
            handoff=handoff,
            timeout_s=float(spec.get("timeout_s", DEFAULT_TIMEOUT_S)),
            max_prompt_chars=int(spec.get("max_prompt_chars", DEFAULT_MAX_PROMPT_CHARS)),
            probe_args=tuple(str(part) for part in probe) if isinstance(probe, list) else ("--version",),
            produces_code=bool(spec.get("produces_code", True)),
            env_allow=tuple(
                str(item) for item in (spec.get("env_allow") or []) if isinstance(item, str)
            ),
            env_from=tuple(
                (str(target), str(source)) for target, source in env_from_spec.items()
            ),
            family=str(spec.get("family") or ""),
            capabilities=tuple(
                str(item).strip().lower()
                for item in (spec.get("capabilities") or [])
                if isinstance(item, str) and item.strip()
            ),
            strengths=_task_list(name, "strengths", spec.get("strengths")),
            weak_at=_task_list(name, "weak_at", spec.get("weak_at")),
            read_only=bool(spec.get("read_only", False)),
            blocked_reason=blocked_reason,
            local_gpu=bool(spec.get("local_gpu", False)),
            counts_against_cap=bool(spec.get("counts_against_cap", True)),
            optional=bool(spec.get("optional", False)),
            proposal=proposal,
            install=tuple(str(item) for item in (spec.get("install") or ())),
            login_hint=login_hint[:200],
            notes=str(spec.get("notes") or ""),
            startup_s=float(spec.get("startup_s", 3.0)),
            idle_s=float(spec.get("idle_s", 90.0)),
            give_up_on=tuple(str(item) for item in spec.get("give_up_on") or () if _compiles(item)),
            done_marker=str(spec.get("done_marker", DEFAULT_DONE_MARKER)),
            submit_suffix=str(spec.get("submit_suffix", "\r")),
            exit_keys=str(spec.get("exit_keys", "\x03")),
            tier=str(spec.get("tier") or "").strip().lower(),
            json_stdout=str(spec.get("json_stdout") or "").strip().lower(),
            usage_file_flag=str(spec.get("usage_file_flag") or "").strip(),
            zero_retention=bool(spec.get("zero_retention", False)),
            review=review,
        )
    if not parsed:
        raise OffloadError("no offload providers are configured")
    return parsed


def _parse_review(name: str, raw: Any) -> ReviewState | None:
    """Parse an optional `review:` mapping on a provider."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise OffloadError(f"provider {name}: review must be a mapping")
    command = tuple(str(part) for part in (raw.get("command") or ()))
    if not command:
        raise OffloadError(f"provider {name}: review command is empty")
    if not any(
        token in part
        for part in command
        for token in (PROMPT_TOKEN, BRIEF_TOKEN, INSTRUCTION_TOKEN)
    ):
        raise OffloadError(
            f"provider {name}: a review command must contain {PROMPT_TOKEN}, "
            f"{BRIEF_TOKEN} or {INSTRUCTION_TOKEN}"
        )
    guard = str(raw.get("guard") or "").strip().lower()
    if guard not in GUARDS:
        raise OffloadError(f"provider {name}: review guard must be one of {', '.join(GUARDS)}")
    timeout_s: float | None = None
    if raw.get("timeout_s") is not None:
        try:
            timeout_s = float(raw["timeout_s"])
        except (TypeError, ValueError) as exc:
            raise OffloadError(f"provider {name}: review timeout_s must be a positive number") from exc
        if timeout_s <= 0:
            raise OffloadError(f"provider {name}: review timeout_s must be a positive number")
    return ReviewState(command=command, guard=guard, timeout_s=timeout_s)


def _policy_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    node = _offload_cfg(cfg).get("policy") or {}
    if not isinstance(node, dict):
        raise OffloadError("offload.policy must be a mapping")
    return node


def policy_enabled(cfg: dict[str, Any]) -> bool:
    return bool(_policy_cfg(cfg).get("enabled", True))


def policy_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    node = _policy_cfg(cfg)
    try:
        cooldown = float(node.get("cooldown_s", DEFAULT_COOLDOWN_S))
        demote = int(node.get("demote_after_failures", 2))
    except (TypeError, ValueError) as exc:
        raise OffloadError("offload.policy values must be numbers") from exc
    return {"cooldown_s": max(0.0, cooldown), "demote_after_failures": max(1, demote)}


# --------------------------------------------------------------------------
# Running
# --------------------------------------------------------------------------
def _log_dir(cfg: dict[str, Any], override: str | os.PathLike[str] | None = None) -> Path:
    if override:
        return Path(override)
    return config_mod.data_dir(cfg) / "logs" / "offload"


# --------------------------------------------------------------------------
# Parallel dispatch
# --------------------------------------------------------------------------
def _parallel_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    node = _offload_cfg(cfg).get("parallel") or {}
    if not isinstance(node, dict):
        raise OffloadError("offload.parallel must be a mapping")
    return node


def parallel_enabled(cfg: dict[str, Any]) -> bool:
    """Off by default: fan-out spends several quotas for one question."""
    return bool(_parallel_cfg(cfg).get("enabled", False))


def parallel_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    node = _parallel_cfg(cfg)
    strategy = str(node.get("strategy") or "race").strip().lower()
    if strategy not in STRATEGIES:
        raise OffloadError(
            f"offload.parallel.strategy must be one of {', '.join(STRATEGIES)}, got '{strategy}'"
        )
    try:
        width = int(node.get("max_parallel", 3))
        per_family = int(node.get("max_per_family", 1))
    except (TypeError, ValueError) as exc:
        raise OffloadError("offload.parallel.max_parallel must be an integer") from exc
    cancel_losers = str(node.get("cancel_losers") or "read_only").strip().lower()
    if cancel_losers not in CANCEL_MODES:
        raise OffloadError(
            f"offload.parallel.cancel_losers must be one of {', '.join(CANCEL_MODES)}"
        )
    return {
        "strategy": strategy,
        "max_parallel": max(1, width),
        "max_per_family": max(0, per_family),
        "cancel_losers": cancel_losers,
    }

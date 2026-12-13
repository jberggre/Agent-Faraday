"""Provider planning, chain resolution, policy ordering, doctor, install and scoreboard."""

from __future__ import annotations

import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import helper_state
from . import usage_widget as usage_widget_mod
from .offload_config import (
    BRIEF_TOKEN,
    INSTRUCTION_TOKEN,
    PROMPT_TOKEN,
    OffloadError,
    Provider,
    _log_dir,
    _offload_cfg,
    enabled,
    policy_enabled,
    policy_settings,
    providers,
)
from .offload_env import (
    missing_env,
    read_secrets,
    safe_env,
    secrets_path,
)
from .offload_proc import BRIEF_INSTRUCTION, _is_windows, _transcript_stamp
from .offload_report import _allowance, _probe, usage
from .offload_state import provider_health
from .offload_brief import _brief_enabled, _validate_prompt

CWD_TOKEN = "{cwd}"
TOKEN_RE = re.compile(r"\{(prompt|cwd|brief|instruction|venv_bin)\}")
INSTALL_TIMEOUT_S = 600.0


def _offload_mod() -> Any:
    return sys.modules.get("faraday_ops.offload")


def plan(
    cfg: dict[str, Any],
    name: str,
    prompt: str,
    *,
    cwd: str | None = None,
    brief: str | os.PathLike[str] | None = None,
    state: str | None = None,
) -> list[str]:
    """The exact argv that will run. Raises rather than building something unrunnable."""
    providers_fn = getattr(_offload_mod(), "providers", providers)
    if state not in (None, "review"):
        raise OffloadError(f"unknown state {state!r}")
    known = providers_fn(cfg)
    provider = known.get(name)
    if provider is None:
        raise OffloadError(
            f"unknown offload provider '{name}' (configured: {', '.join(sorted(known)) or 'none'})"
        )
    if provider.mode == "interactive":
        detail = (provider.notes or "no scriptable mode").rstrip(".")
        raise OffloadError(
            f"'{name}' is configured as interactive and is refused: {detail}. "
            "Use mode: tty for a TUI, or mode: batch for a headless client."
        )
    if state == "review" and not provider.read_only:
        from . import offload_review

        provider = offload_review.review_provider(provider)
    text = _validate_prompt(provider, prompt)
    wants_file = any(
        token in part for part in provider.command for token in (BRIEF_TOKEN, INSTRUCTION_TOKEN)
    )
    if wants_file and brief is None and not _brief_enabled(cfg):
        raise OffloadError(
            f"'{name}' is handed a brief file, but offload.brief.enabled is false. "
            f"Turn the brief back on, or give this provider a {PROMPT_TOKEN} command."
        )
    brief_path = str(brief) if brief is not None else "<brief.md>"
    # One pass over the command: a prompt containing "{cwd}" must not be re-read
    # as a token, and the brief path must survive expansion untouched.
    values = {
        "prompt": text,
        "cwd": str(cwd or ""),
        "brief": brief_path,
        # The running interpreter's directory: lets a provider's allow-list name
        # this project's python/pytest/ruff without a path written into config.
        "venv_bin": str(Path(sys.executable).parent),
        "instruction": BRIEF_INSTRUCTION.replace(BRIEF_TOKEN, brief_path),
    }
    return [TOKEN_RE.sub(lambda match: values[match.group(1)], part) for part in provider.command]


def resolve_chain(cfg: dict[str, Any], override: Sequence[str] | None = None) -> list[str]:
    """The provider order `auto` walks. Unknown names are a config error, not a skip."""
    providers_fn = getattr(_offload_mod(), "providers", providers)
    known = providers_fn(cfg)
    if override is not None:
        names = [str(entry) for entry in override]
    else:
        configured = _offload_cfg(cfg).get("chain")
        names = [str(entry) for entry in configured] if configured else list(known)
    if not names:
        raise OffloadError("offload.chain is empty")
    unknown = [entry for entry in names if entry not in known]
    if unknown:
        raise OffloadError(
            f"offload.chain names unknown providers: {', '.join(unknown)} "
            f"(configured: {', '.join(sorted(known))})"
        )
    # A provider whose terms forbid automated use is never part of a walk.
    names = [entry for entry in names if not known[entry].blocked_reason]
    if not names:
        raise OffloadError("offload.chain has no usable provider")
    return names


def child_env(
    cfg: dict[str, Any], provider: Provider, base: dict[str, str] | None = None
) -> dict[str, str]:
    """The child's environment: the allowlist, then the secrets it may see.

    The process environment wins, so an exported variable overrides the file; only
    names this provider lists are filled from it, so the file being readable does
    not hand one agent another's key. `env_from` renames on the way in, which is
    how a second Google account reaches a CLI that accepts exactly one name.
    """
    env = safe_env(provider, base)
    secrets = read_secrets(cfg)
    if not secrets:
        return env
    for name in provider.env_allow:
        if name not in env and name in secrets:
            env[name] = secrets[name]
    for target, source in provider.env_from:
        value = secrets.get(source)
        if value:
            env[target] = value
    return env


def apply_policy(
    cfg: dict[str, Any],
    names: Sequence[str],
    *,
    log_dir: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Order the chain by what just happened, and label who was moved.

    Healthy first, demoted next, a provider in a cooldown the provider itself
    asked for last. If every provider is unhealthy the configured order is kept: a
    stale opinion must not make the runner refuse to try anything at all.
    """
    health_fn = getattr(_offload_mod(), "provider_health", provider_health)
    ordered = [str(name) for name in names]
    if not policy_enabled(cfg):
        return ordered, {}
    try:
        settings = policy_settings(cfg)
    except OffloadError:
        return ordered, {}
    try:
        used_up = usage_widget_mod.spent(cfg, now=now)
    except Exception:  # noqa: BLE001 - the owner's widget never decides whether anything can be asked
        used_up = {}
    health = health_fn(cfg, log_dir=log_dir, now=now)
    healthy: list[str] = []
    spent: list[str] = []
    demoted: list[str] = []
    cooled: list[str] = []
    needs_login: list[str] = []
    reasons: dict[str, str] = {}
    for name in ordered:
        entry = health.get(name) or {}
        if entry.get("needs_login"):
            needs_login.append(name)
            reasons[name] = (
                f"needs sign-in ({name}); sign in, then run a task to clear this"
            )
        elif entry.get("cooldown_s", 0) > 0:
            cooled.append(name)
            reasons[name] = helper_state.rest_words(entry, now)
        elif entry.get("failures", 0) >= settings["demote_after_failures"]:
            demoted.append(name)
            reasons[name] = f"{entry['failures']} consecutive failures"
        elif said := used_up.get(name) or used_up.get(name.split("-", 1)[0]):
            spent.append(name)
            reasons[name] = said
        else:
            healthy.append(name)
    healthy = _paced(cfg, healthy, reasons, now)
    if not healthy and not spent:
        non_login = [name for name in ordered if name not in needs_login]
        login_reasons = {name: reasons[name] for name in needs_login}
        return non_login + needs_login, login_reasons
    return healthy + demoted + cooled + spent + needs_login, reasons


def _paced(cfg: dict[str, Any], names: list[str], reasons: dict[str, str], now: datetime | None) -> list[str]:
    """With "use all paid usage" on, paid helpers behind their pace first and those ahead of it last."""
    from .usage_monitor import monitor as usage_monitor

    try:
        decided = usage_monitor.pace(cfg, names, now=now or datetime.now(UTC))
    except Exception:  # noqa: BLE001 - a bad reading never decides whether anything can be asked
        return names
    rank = {"push": 0, "hold": 2}
    for name, decision in decided.items():
        if decision.verdict in rank:
            reasons.setdefault(name, f"pace: {decision.reason}")
    return sorted(names, key=lambda name: rank.get(decided[name].verdict, 1) if name in decided else 1)


def _helper_state(provider: Any, binary: str | None, health: dict[str, Any]) -> tuple[str, str]:
    """(state, words) for one helper: ready, resting, needs_sign_in, blocked, not_installed or not_scriptable."""
    is_win_fn = getattr(_offload_mod(), "_is_windows", _is_windows)
    blocked = getattr(provider, "blocked_reason", "")
    mode = getattr(provider, "mode", "batch")
    if blocked:
        return "blocked", f"blocked: {blocked}"
    if mode == "interactive":
        return "not_scriptable", getattr(provider, "notes", "") or "interactive client: no scriptable entry point"
    if mode == "tty" and is_win_fn():
        return "not_scriptable", (
            "tty mode needs a POSIX pty; run this provider on the hub, or drive the "
            "Windows client inside WSL/tmux (freebuff.cmd is a console app either way)"
        )
    if binary is None:
        return "not_installed", f"{provider.binary} is not on PATH"
    if health.get("needs_login"):
        return "needs_sign_in", f"needs sign-in ({provider.name}); sign in, then run a task to clear this"
    if resting := helper_state.rest_words(health):
        return "resting", resting
    if mode == "tty":
        return "ready", "ready (interactive pty; needs the completion marker)"
    return "ready", "ready"


def helper_states(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Each helper's state, cheaply: no helper is started, so the App can ask often."""
    facade = _offload_mod()
    providers_fn = getattr(facade, "providers", providers)
    health_fn = getattr(facade, "provider_health", provider_health)
    shutil_mod = getattr(facade, "shutil", shutil)

    health = health_fn(cfg)
    rows: list[dict[str, Any]] = []
    for provider in providers_fn(cfg).values():
        binary = shutil_mod.which(provider.binary)
        state, reason = _helper_state(provider, binary, health.get(provider.name, {}))
        rows.append(
            {
                "name": provider.name,
                "state": state,
                "reason": reason,
                "installed": binary is not None,
                # What signing in means for this helper: its own program, run once by the owner.
                "command": provider.binary,
                "hint": getattr(provider, "login_hint", "") or "",
            }
        )
    return rows


def doctor(cfg: dict[str, Any]) -> dict[str, Any]:
    """What is installed, what is scriptable, and how much has been spent today."""
    facade = _offload_mod()
    providers_fn = getattr(facade, "providers", providers)
    health_fn = getattr(facade, "provider_health", provider_health)
    probe_fn = getattr(facade, "_probe", _probe)
    shutil_mod = getattr(facade, "shutil", shutil)

    try:
        chain = resolve_chain(cfg)
    except OffloadError:
        chain = []
    secrets = read_secrets(cfg)
    effective, policy_notes = apply_policy(cfg, chain) if chain else ([], {})
    report: dict[str, Any] = {
        "enabled": enabled(cfg),
        "chain": chain,
        "effective_chain": effective,
        "policy_notes": policy_notes,
        "secrets_file": str(secrets_path(cfg)),
        "secrets_present": bool(secrets),
        "health": health_fn(cfg),
        "providers": [],
        "usage": usage(cfg),
        "allowance": _allowance(cfg),
    }
    for provider in providers_fn(cfg).values():
        binary = shutil_mod.which(provider.binary)
        state, reason = _helper_state(provider, binary, report["health"].get(provider.name, {}))
        # A resting helper is still usable: the router skips it until its rest is over.
        usable = state in ("ready", "resting")
        review_status = None
        if provider.review is not None:
            from . import offload_review

            review_status = offload_review.status_line(cfg, provider)
        entry: dict[str, Any] = {
            "name": provider.name,
            "state": state,
            "mode": provider.mode,
            "binary": binary,
            "installed": binary is not None,
            "usable": usable,
            "version": probe_fn(provider) if binary and not provider.blocked_reason else None,
            "produces_code": provider.produces_code,
        }
        if review_status is not None:
            entry["review_status"] = review_status
        report["providers"].append(
            {
                **entry,
                "handoff": provider.handoff,
                "family": provider.family,
                "read_only": provider.read_only,
                "in_chain": provider.name in chain,
                "missing_env": missing_env(provider, secrets),
                "install": " ".join(provider.install),
                "reason": reason,
                "notes": provider.notes,
            }
        )
    return report


def install_missing(
    cfg: dict[str, Any],
    *,
    dry_run: bool = False,
    confirm: Callable[[list[tuple[str, list[str]]]], bool] | None = None,
) -> list[dict[str, Any]]:
    """Provision the configured CLIs that are not on PATH. Explicit call only.

    Best effort on purpose: a hub without npm still bootstraps, and `--doctor`
    reports exactly which binary is still absent rather than pretending.
    """
    facade = _offload_mod()
    providers_fn = getattr(facade, "providers", providers)
    shutil_mod = getattr(facade, "shutil", shutil)
    subproc_mod = getattr(facade, "subprocess", subprocess)

    reports: list[dict[str, Any]] = []
    if confirm is not None and not dry_run:
        # An installer can be `curl ... | bash`: show every command and let the caller say no
        # before the first one runs.
        pending = [
            (provider.name, list(provider.install))
            for provider in providers_fn(cfg).values()
            if provider.install and shutil_mod.which(provider.binary) is None and not provider.blocked_reason
        ]
        if pending and not confirm(pending):
            return [
                {"provider": name, "installed": False, "ran": False, "declined": True, "argv": argv}
                for name, argv in pending
            ]
    for provider in providers_fn(cfg).values():
        if provider.blocked_reason:
            continue
        if shutil_mod.which(provider.binary) is not None:
            reports.append({"provider": provider.name, "installed": True, "ran": False})
            continue
        argv = list(provider.install)
        if not argv:
            reports.append(
                {
                    "provider": provider.name,
                    "installed": False,
                    "ran": False,
                    "reason": "no install command configured",
                }
            )
            continue
        if dry_run:
            reports.append(
                {
                    "provider": provider.name,
                    "installed": False,
                    "ran": False,
                    "argv": argv,
                    "reason": "dry_run: install command built, nothing executed",
                }
            )
            continue
        started = time.perf_counter()
        try:
            process = subproc_mod.run(
                argv,
                capture_output=True,
                text=True,
                timeout=INSTALL_TIMEOUT_S,
                stdin=subprocess.DEVNULL,
                env=safe_env(),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            reports.append(
                {"provider": provider.name, "installed": False, "ran": True, "ok": False,
                 "reason": str(exc)}
            )
            continue
        tail = "\n".join((process.stdout or process.stderr or "").strip().splitlines()[-3:])
        reports.append(
            {
                "provider": provider.name,
                "installed": shutil_mod.which(provider.binary) is not None,
                "ran": True,
                "ok": process.returncode == 0,
                "exit_code": process.returncode,
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "tail": tail[:400],
            }
        )
    return reports


def scoreboard(
    cfg: dict[str, Any],
    *,
    days: int = 7,
    log_dir: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Per-provider runs, outcomes and latency from this week's transcripts.

    The point is to tune `offload.chain` with evidence instead of preference: a
    provider that is usually blocked or slow should not be first in line.
    """
    directory = _log_dir(cfg, log_dir)
    moment = now or datetime.now(UTC)
    cutoff = moment - timedelta(days=max(1, int(days)))
    per_provider: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        stamp = _transcript_stamp(path)
        if stamp is not None and stamp < cutoff:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        per_provider.setdefault(str(payload.get("provider") or "unknown"), []).append(payload)

    def summarise(records: list[dict[str, Any]]) -> dict[str, Any]:
        durations = sorted(
            int(record.get("duration_ms") or 0) for record in records if record.get("ran")
        )
        return {
            "runs": len(records),
            "ok": sum(1 for record in records if record.get("ok")),
            "blocked": sum(1 for record in records if record.get("blocked")),
            "timed_out": sum(1 for record in records if record.get("timed_out")),
            "median_ms": int(statistics.median(durations)) if durations else None,
            "p90_ms": durations[min(len(durations) - 1, round(0.9 * (len(durations) - 1)))]
            if durations
            else None,
            "last_reason": str(records[-1].get("reason") or "") if records else "",
        }

    provider_rows = {name: summarise(records) for name, records in per_provider.items()}
    total = {
        "runs": sum(entry["runs"] for entry in provider_rows.values()),
        "ok": sum(entry["ok"] for entry in provider_rows.values()),
        "blocked": sum(entry["blocked"] for entry in provider_rows.values()),
    }
    try:
        chain = resolve_chain(cfg)
    except OffloadError:
        chain = []
    return {
        "days": max(1, int(days)),
        "since": cutoff.isoformat(),
        "chain": chain,
        "total": total,
        "providers": provider_rows,
    }

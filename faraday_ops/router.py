"""The waterfall: which free agent a task actually goes to, and why not.

`faraday_ops.offload` already knows how to run a provider, what it costs against
the daily cap, and what just happened to it. This module answers the question
above it: given a need (`vision`, `code`, `local`), which configured provider is
eligible, in what order, and what was skipped.

Two rules are deliberate:

* **Capability is declared, not guessed.** A provider says what it can do in
  `config.yaml`; a task says what it needs. `gemini` being a Google CLI does not
  make it able to see an image, and `opencode` being an editor does not make it
  read-only.
* **Policy ordering is `offload`'s.** Health, demotion and a provider's own
  cooldown are read from the state `offload` already writes, so the waterfall
  and a fan-out never disagree about who is healthy.

Nothing here retries or runs anything; `plan()` is cheap enough to call from a
status line, and `route()` names the first name a caller should try.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import helper_state
from . import offload as offload_mod
from . import offload_review
from . import paths
from . import quota_pools
from . import roster as roster_mod
from .usage_monitor import monitor as usage_monitor

ROUTING_NAME = "routing.json"
SCHEMA_VERSION = 2
KNOWN_CAPABILITIES = ("text", "vision", "code", "write", "tools", "local", "interactive")


class RoutingError(ValueError):
    """The routing file, or the request against it, is not usable."""


def routing_path(path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else paths.routing_file()


def _names(value: Any, label: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RoutingError(f"{label} must be a list of provider names")
    return list(value)


def _roles(value: Any) -> dict[str, list[str]]:
    """The roster: job -> the helpers switched on for it, in order.

    A job that is absent routes as before; an empty list means nobody does it.
    Unknown job or helper names are kept so a helper briefly missing from config
    keeps its place; `plan` ignores them.
    """
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise RoutingError("routing.roles must be an object of job -> provider names")
    return {str(role): _names(names, f"routing.roles.{role}") for role, names in value.items()}


def load_routing(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    target = routing_path(path)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"schema_version": SCHEMA_VERSION, "order": [], "disabled": [], "roles": {}}
    except (OSError, json.JSONDecodeError) as exc:
        raise RoutingError(f"cannot read {target}: {exc}") from exc
    if not isinstance(payload, dict):
        raise RoutingError(f"{target} is not a JSON object")
    order = payload.get("order") or []
    disabled = payload.get("disabled") or []
    if not isinstance(order, list) or not all(isinstance(item, str) for item in order):
        raise RoutingError("routing.order must be a list of provider names")
    if not isinstance(disabled, list) or not all(isinstance(item, str) for item in disabled):
        raise RoutingError("routing.disabled must be a list of provider names")
    return {
        "schema_version": int(payload.get("schema_version", SCHEMA_VERSION)),
        "order": order,
        "disabled": disabled,
        "roles": _roles(payload.get("roles")),
    }


def save_routing(payload: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    target = routing_path(path)
    clean = {
        "schema_version": SCHEMA_VERSION,
        "order": [str(name) for name in payload.get("order") or []],
        "disabled": [str(name) for name in payload.get("disabled") or []],
        "roles": {
            str(role): [str(name) for name in names or []]
            for role, names in (payload.get("roles") or {}).items()
        },
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(clean, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, target)
    return target


def capabilities(provider: offload_mod.Provider) -> frozenset[str]:
    """What this provider can do, declared plus the two facts the config implies."""
    out = set(provider.capabilities)
    out.add("text")
    if provider.produces_code:
        out.add("code")
    if not provider.read_only:
        out.add("write")
    if provider.family == "local":
        out.add("local")
    if provider.mode == "tty":
        out.add("interactive")
    return frozenset(out)


def _cap(cfg: dict[str, Any], name: str, default: Any = None) -> Any:
    return config_mod.get(cfg, "offload", "parallel", name, default=default)


def _capability_map(cfg: dict[str, Any]) -> dict[str, frozenset[str]]:
    return {name: capabilities(provider) for name, provider in offload_mod.providers(cfg).items()}


def probe(cfg: dict[str, Any], name: str, *, timeout_s: float = 8.0) -> dict[str, Any]:
    """Is this provider installed, configured and answering?

    A version string is evidence that the binary runs, not that the account has a
    quota left; `--doctor` says the same thing and this repeats rather than
    improves on it.
    """
    configured = offload_mod.providers(cfg)
    provider = configured.get(name)
    if provider is None:
        return {"name": name, "ok": False, "reason": f"no provider named {name!r}"}
    if provider.blocked_reason:
        return {"name": name, "ok": False, "reason": f"blocked: {provider.blocked_reason}"}
    secrets = offload_mod.read_secrets(cfg)
    missing = offload_mod.missing_env(provider, secrets)
    binary = shutil.which(provider.binary)
    report: dict[str, Any] = {
        "name": name,
        "ok": False,
        "binary": binary or "",
        "installed": binary is not None,
        "missing_env": missing,
        "mode": provider.mode,
    }
    if binary is None:
        report["reason"] = f"{provider.binary} is not installed or not on PATH"
        return report
    if missing:
        report["reason"] = "missing environment: " + ", ".join(missing)
        return report
    if os.environ.get("FARADAY_NO_HELPER_PROBE") == "1":
        report["reason"] = "helper probes are off (FARADAY_NO_HELPER_PROBE=1)"
        return report
    try:
        result = subprocess.run(
            [binary, *provider.probe_args],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            stdin=subprocess.DEVNULL,
            # The console holds every hydrated key; `--version` gets only
            # what this provider is allowed to see.
            env=offload_mod.safe_env(provider),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        report["reason"] = f"probe failed: {type(exc).__name__}: {exc}"
        return report
    text = (result.stdout or result.stderr or "").strip()
    report["version"] = text.splitlines()[0][:200] if text else ""
    report["returncode"] = result.returncode
    report["ok"] = True
    return report


def cancel(process: Any) -> bool:
    """Stop one running provider process tree.

    The mechanism is `offload`'s process-group kill, deliberately not a second
    implementation: a provider that could edit is never cancelled by a fan-out,
    and `/retry` checkpoints the worktree first. Returns whether a kill was
    issued, not whether the child exited.
    """
    if process is None or not hasattr(process, "poll"):
        return False
    try:
        offload_mod._kill(process)
    except Exception:  # noqa: BLE001
        return False
    return True


def plan(
    cfg: dict[str, Any],
    *,
    need: Iterable[str] = (),
    task: str | None = None,
    importance: str | None = None,
    only_read_only: bool | None = None,
    review_only: bool | None = None,
    now: datetime | None = None,
    routing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The eligible order, and one reason for every name left out.

    `need` filters (a provider lacking a capability is out). `task` and `importance`
    order eligible providers by declared strength, resetting-quota burn windows, and
    free-cloud -> subscription -> local GPU conservation policy.
    """
    if review_only is None and only_read_only is not None:
        review_only = only_read_only
    moment = now or datetime.now(UTC)
    wanted = {str(item).strip().lower() for item in need if str(item).strip()}
    unknown = sorted(wanted - set(KNOWN_CAPABILITIES))
    if unknown:
        raise RoutingError(f"unknown capability: {', '.join(unknown)}")
    if task is not None and task not in offload_mod.KNOWN_TASKS:
        raise RoutingError(
            f"unknown task: {task} (known: {', '.join(offload_mod.KNOWN_TASKS)})"
        )
    if importance is not None and str(importance).strip().lower() not in quota_pools.IMPORTANCE_LEVELS:
        raise RoutingError(
            f"unknown importance: {importance} (known: {', '.join(quota_pools.IMPORTANCE_LEVELS)})"
        )
    configured = offload_mod.providers(cfg)
    caps = _capability_map(cfg)
    routing = routing if routing is not None else load_routing()
    disabled = set(routing.get("disabled") or [])
    roles = routing.get("roles") or {}
    role_list: list[str] | None = None
    if task is not None and isinstance(roles, dict) and task in roles:
        role_list = [name for name in roles.get(task) or [] if isinstance(name, str)]
    role_label = roster_mod.label(task) if task else ""
    health = offload_mod.provider_health(cfg, now=moment)

    configured_chain = offload_mod.resolve_chain(cfg)
    preferred = [name for name in (routing.get("order") or []) if name in configured]
    base = preferred + [name for name in configured_chain if name not in preferred]
    for name in configured:
        if name not in base:
            base.append(name)
    ordered, moved = offload_mod.apply_policy(cfg, base, now=moment)

    family_cap = _cap(cfg, "max_per_family", 1)
    try:
        family_cap = max(1, int(family_cap))
    except (TypeError, ValueError):
        family_cap = 1

    skipped: list[dict[str, str]] = []
    chosen: list[str] = []
    families: dict[str, int] = {}
    for name in ordered:
        provider = configured.get(name)
        if provider is None:
            skipped.append({"name": name, "reason": "not configured"})
            continue
        if provider.blocked_reason:
            skipped.append({"name": name, "reason": f"blocked: {provider.blocked_reason}"})
            continue
        if role_list is not None and name not in role_list:
            skipped.append({"name": name, "reason": f"off for {role_label} in the roster"})
            continue
        if review_only is True:
            capable, reason = offload_review.review_capable(cfg, provider)
            if not capable:
                skipped.append({"name": name, "reason": reason})
                continue
        if review_only is False and provider.read_only:
            skipped.append({"name": name, "reason": "read-only provider skipped for write delegation"})
            continue
        if not provider.produces_code and "no-code" in wanted:
            skipped.append({"name": name, "reason": "does not produce code"})
            continue
        missing = wanted - caps.get(name, frozenset())
        if missing:
            skipped.append(
                {"name": name, "reason": "lacks " + ", ".join(sorted(missing))}
            )
            continue
        entry = health.get(name) or {}
        if entry.get("needs_login"):
            skipped.append(
                {
                    "name": name,
                    "reason": (
                        f"needs sign-in ({name}); sign in, then run a task to clear this"
                    ),
                }
            )
            continue
        if int(entry.get("cooldown_s") or 0) > 0:
            skipped.append(
                {"name": name, "reason": helper_state.rest_words(entry, moment)}
            )
            continue
        if name in disabled:
            skipped.append({"name": name, "reason": "disabled in routing.json"})
            continue
        family = provider.family or name
        used = families.get(family, 0)
        if wanted & {"vision", "text", "code"} and used >= family_cap:
            skipped.append({"name": name, "reason": f"family {family} already at {family_cap}"})
            continue
        families[family] = used + 1
        chosen.append(name)

    pools = quota_pools.pool_status(cfg, now=moment)
    if role_list is not None:
        # The owner put this job's helpers in order; that order replaces strengths and quota policy.
        chosen.sort(key=role_list.index)
    elif task is not None or importance is not None or any(row.get("burn_active") for row in pools):
        chosen.sort(
            key=lambda name: quota_pools.priority_key(
                cfg,
                configured[name],
                task=task,
                importance=importance,
                need=wanted,
                pools=pools,
                now=moment,
            )
        )
    paced = _pace(cfg, chosen, moment)
    if paced:
        # "Use all paid usage": a paid helper behind its pace goes first, one ahead of it waits. A stable
        # sort, so the order above (the owner's for a job) holds among helpers with the same verdict.
        rank = {"push": 0, "hold": 2, "spent": 2}
        chosen.sort(key=lambda name: rank.get(paced[name]["verdict"], 1) if name in paced else 1)
    return {
        "ok": bool(chosen),
        "task": task,
        "importance": importance,
        "order": chosen,
        "skipped": skipped,
        "need": sorted(wanted),
        "moved": moved,
        "family_cap": family_cap,
        "burn_pools": [row["id"] for row in pools if row.get("burn_active")],
        "pace": paced,
        "capabilities": {name: sorted(value) for name, value in caps.items()},
        "roles_used": role_list is not None,
        "role_empty": role_list is not None and not any(name in configured for name in role_list),
        "reason": (
            ""
            if chosen
            else f"no helper is on for {role_label} in the roster"
            if role_list is not None and not any(name in configured for name in role_list)
            else "no configured provider satisfies the need"
        ),
    }


def _pace(cfg: dict[str, Any], names: Sequence[str], now: datetime) -> dict[str, dict[str, str]]:
    try:
        decided = usage_monitor.pace(cfg, names, now=now)
    except Exception:  # noqa: BLE001 - a bad reading never decides whether anything can be asked
        return {}
    return {name: {"verdict": d.verdict, "reason": d.reason} for name, d in decided.items()}


def route(cfg: dict[str, Any], *, need: Iterable[str] = (), now: datetime | None = None) -> str:
    plan_result = plan(cfg, need=need, now=now)
    order: Sequence[str] = plan_result["order"]
    return order[0] if order else ""


def reorder(cfg: dict[str, Any], name: str, *, direction: int = -1) -> dict[str, Any]:
    """Move one provider up (`-1`) or down (`+1`) in the persisted order."""
    configured = offload_mod.providers(cfg)
    if name not in configured:
        raise RoutingError(f"no provider named {name!r}")
    routing = load_routing()
    current = [item for item in (routing.get("order") or []) if item in configured]
    for item in offload_mod.resolve_chain(cfg):
        if item in configured and item not in current:
            current.append(item)
    if name not in current:
        current.append(name)
    index = current.index(name)
    target = index + (1 if direction > 0 else -1)
    if 0 <= target < len(current):
        current[index], current[target] = current[target], current[index]
    routing["order"] = current
    save_routing(routing)
    return {"ok": True, "order": current}


def toggle(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    configured = offload_mod.providers(cfg)
    if name not in configured:
        raise RoutingError(f"no provider named {name!r}")
    routing = load_routing()
    disabled = set(routing.get("disabled") or [])
    if name in disabled:
        disabled.discard(name)
    else:
        disabled.add(name)
    routing["disabled"] = sorted(disabled)
    save_routing(routing)
    return {"ok": True, "name": name, "enabled": name not in disabled}

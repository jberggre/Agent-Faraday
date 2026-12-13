"""Parallel race and gather fan-out runner for offload providers."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any

from .offload_config import (
    STRATEGIES,
    OffloadError,
    enabled,
    parallel_enabled,
    parallel_settings,
    providers,
)
from .offload_env import resolve_cwd
from .offload_plan import apply_policy, resolve_chain
from .offload_report import _uncapped_names, compare_replies, usage
from .offload_run import run


def _offload_mod() -> Any:
    return sys.modules.get("faraday_ops.offload")


def run_parallel(
    cfg: dict[str, Any],
    prompt: str,
    *,
    only: Sequence[str] | None = None,
    strategy: str | None = None,
    cwd: str | None = None,
    timeout_s: float | None = None,
    dry_run: bool = False,
    log_dir: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    now: datetime | None = None,
    state: str | None = None,
) -> dict[str, Any]:
    """Put one brief to several free agents at once, and report who answered.

    Each worker is a normal `run()`: same allowlisted environment, same argv-only
    invocation, same hard timeout, and a transcript per attempt. Fan-out changes
    the order of spending, not the trust model - every reply is still unverified.

    `strategy: race` reports the first completion and `gather` reports all of
    them; `gather` is only `ok` when every run completed, so a partial gather is
    visible instead of reading as success.
    """
    facade = _offload_mod()
    providers_fn = getattr(facade, "providers", providers)
    run_fn = getattr(facade, "run", run)
    shutil_mod = getattr(facade, "shutil", shutil)

    report: dict[str, Any] = {
        "ok": False,
        "provider": "parallel",
        "strategy": "",
        "ran": False,
        "reason": "",
        "duration_ms": 0,
        "requires_verification": True,
        "verified": None,
        "prompt_sha256": "",
        "winner": None,
        "agreement": "",
        "compared": [],
        "diff": "",
        "cancelled": [],
        "peers": [],
        "policy": {},
        "outcomes": [],
        "skipped": [],
        "not_run": [],
    }
    if not enabled(cfg):
        report["reason"] = "offload_disabled"
        return report
    if not parallel_enabled(cfg):
        report["reason"] = "offload.parallel.enabled is false; use provider: auto for the chain"
        return report
    try:
        settings = parallel_settings(cfg)
    except OffloadError as exc:
        report["reason"] = str(exc)
        return report
    chosen = (strategy or settings["strategy"]).strip().lower()
    if chosen not in STRATEGIES:
        report["reason"] = f"strategy must be one of {', '.join(STRATEGIES)}, got '{chosen}'"
        return report
    report["strategy"] = chosen
    if not (prompt or "").strip():
        report["reason"] = "an offload needs a prompt"
        return report
    try:
        names = resolve_chain(cfg, only)
        resolve_cwd(cfg, cwd)
        known = providers_fn(cfg)
    except OffloadError as exc:
        report["reason"] = str(exc)
        return report

    ordered, notes = apply_policy(cfg, names, log_dir=log_dir, now=now)
    report["policy"] = notes
    available: list[str] = []
    for name in ordered:
        if notes.get(name, "").startswith("needs sign-in"):
            report["skipped"].append({"provider": name, "reason": notes[name]})
            continue
        if shutil_mod.which(known[name].binary) is None:
            report["skipped"].append({"provider": name, "reason": "not installed"})
            continue
        available.append(name)
    if not available:
        report["reason"] = "no provider is installed; run offload --install-missing"
        return report

    # A provider that just asked for a cooldown is not spawned: re-asking spends a
    # slot and a timeout to relearn the same 429. If that leaves nothing, the
    # cooldown is ignored rather than making a fan-out impossible.
    cooled = [name for name in available if notes.get(name, "").startswith("cooldown")]
    candidates = [name for name in available if name not in cooled]
    if candidates:
        for name in cooled:
            report["skipped"].append({"provider": name, "reason": notes[name]})
    else:
        candidates = available

    queued: list[str] = []
    families: Counter[str] = Counter()
    for name in candidates:
        family = known[name].family or name
        if settings["max_per_family"] and families[family] >= settings["max_per_family"]:
            report["skipped"].append(
                {"provider": name, "reason": f"family '{family}' already in this fan-out"}
            )
            continue
        if len(queued) >= settings["max_parallel"]:
            report["not_run"].append(name)
            continue
        queued.append(name)
        families[family] += 1
    report["peers"] = list(queued)
    if not queued:
        report["reason"] = "no provider is eligible for a fan-out"
        return report
    if dry_run:
        for name in queued:
            report["outcomes"].append(
                run_fn(
                    cfg,
                    name,
                    prompt,
                    cwd=cwd,
                    timeout_s=timeout_s,
                    dry_run=True,
                    log_dir=log_dir,
                    env=env,
                    now=now,
                )
            )
        report["ok"] = all(entry["ok"] for entry in report["outcomes"])
        report["reason"] = "dry_run: argv built for each provider, nothing executed"
        return report

    # The cap is a spend limit, so slots are reserved once, up front: N workers
    # cannot each read the same pre-run count and all decide they fit.
    spend = usage(cfg, log_dir=log_dir, now=now)
    cap = spend["daily_cap"]
    if cap:
        uncapped = _uncapped_names(cfg)
        remaining = max(0, cap - spend["runs"])
        paid = [name for name in queued if name not in uncapped]
        free = [name for name in queued if name in uncapped]
        if remaining < len(paid):
            report["not_run"] = paid[remaining:] + report["not_run"]
            paid = paid[:remaining]
        keep = set(paid) | set(free)
        queued = [name for name in queued if name in keep]
        if not queued:
            report["reason"] = f"daily_cap_reached: {spend['runs']} of {cap} runs used today"
            return report

    started = time.perf_counter()
    events = {name: threading.Event() for name in queued}
    with ThreadPoolExecutor(max_workers=len(queued)) as pool:
        futures = {
            pool.submit(
                run_fn,
                cfg,
                name,
                prompt,
                cwd=cwd,
                timeout_s=timeout_s,
                log_dir=log_dir,
                env=env,
                now=now,
                cancel=events[name],
                state=state,
            ): name
            for name in queued
        }
        for future in as_completed(futures):
            name = futures[future]
            try:
                outcome = future.result()
                report["outcomes"].append(outcome)
                if (
                    outcome.get("ok")
                    and chosen == "race"
                    and settings["cancel_losers"] == "read_only"
                ):
                    # Only a peer that cannot write (read-only, or running in review state)
                    # may be stopped, so no half-applied edit is lost.
                    for peer in queued:
                        if peer != name and (known[peer].read_only or state == "review"):
                            events[peer].set()
            except (OffloadError, OSError, subprocess.SubprocessError, ValueError) as exc:
                # A provider that breaks its own run must not lose the others, but
                # anything outside these is a bug here and should surface.
                report["outcomes"].append(
                    {
                        "ok": False,
                        "provider": name,
                        "ran": False,
                        "reason": f"runner error: {exc}",
                        "stdout": "",
                        "stderr": "",
                        "duration_ms": 0,
                    }
                )
    report["duration_ms"] = int((time.perf_counter() - started) * 1000)
    report["ran"] = any(entry.get("ran") for entry in report["outcomes"])

    winners = [entry for entry in report["outcomes"] if entry.get("ok")]
    report["winner"] = winners[0]["provider"] if winners else None
    report["cancelled"] = [
        str(entry.get("provider")) for entry in report["outcomes"] if entry.get("cancelled")
    ]
    if report["outcomes"]:
        report["prompt_sha256"] = str(report["outcomes"][0].get("prompt_sha256") or "")
    if chosen == "gather":
        comparison = compare_replies(report["outcomes"])
        report["agreement"] = comparison["agreement"]
        report["compared"] = comparison["providers"]
        report["diff"] = comparison["diff"]
        # Divergent replies name no winner: choosing one would be a verdict this
        # runner is not entitled to make.
        report["winner"] = comparison["winner"] if winners else None
    else:
        report["agreement"] = "single" if winners else "none"
    if not winners:
        report["reason"] = "no provider completed: " + "; ".join(
            f"{entry.get('provider')} {entry.get('reason') or 'failed'}"
            for entry in report["outcomes"]
        )
        return report
    report["ok"] = len(winners) == len(report["outcomes"]) if chosen == "gather" else True
    detail = f"{len(winners)} of {len(report['outcomes'])} completed; output is unverified"
    if chosen == "gather" and report["ok"] and report.get("agreement"):
        detail += f"; replies {report['agreement']}"
    if report["cancelled"]:
        detail += "; cancelled after a winner: " + ", ".join(report["cancelled"])
    if chosen == "gather" and not report["ok"]:
        detail = "gather was partial: " + "; ".join(
            f"{entry.get('provider')} {entry.get('reason') or 'failed'}"
            for entry in report["outcomes"]
            if not entry.get("ok")
        )
    if report["not_run"]:
        detail += (
            "; not launched (max_parallel or daily cap): "
            + ", ".join(report["not_run"])
        )
    report["reason"] = detail
    return report

"""Answer a run's approvals without a human, for headless runs and benchmarks.

`approve="sandboxed"` grants every approval except network ones and a commit the
task did not ask for, so a caller
must first have checked that a usable sandbox bounds what a command can reach.
`approve="none"` grants nothing: the run waits, then is cancelled at the timeout.
`approve="readonly"` declines every approval at once ("skip": the model is told and
carries on), so a run can read and answer but never change anything.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any

from . import consent as consent_mod
from .errors import WorkbenchError

# Whether the task asked for a commit. Standing instructions already say "only when the
# task asks", but the local model still committed unasked in 2 of 6 measured runs.
_NO_COMMIT = re.compile(r"\b(?:don'?t|do not|never|without|no need to|not)\s+(?:\w+\s+){0,2}?(?:commit|check\w* in)\w*", re.IGNORECASE)
_COMMIT = re.compile(r"\bcommit(?!ment)|\bcheck(?:ed|ing)?(?: (?:it|this|that|them|everything|the changes))? in\b(?! (?:the|with|on)\b)", re.IGNORECASE)


def asks_for_commit(task: str) -> bool:
    """Whether the owner's words ask for a commit; anything they rule out does not count."""
    return bool(_COMMIT.search(_NO_COMMIT.sub(" ", task.replace("\u2019", "'"))))


TERMINAL = {"succeeded", "failed", "cancelled"}

_STALE_CODES = frozenset({"approval_stale", "approval_used", "approval_expired"})


def _answer(runtime: Any, run_id: str, approval_id: str, decision: Any) -> bool:
    """Answer one approval; return True if granted, False if stale/used/expired."""
    try:
        runtime.approve(run_id, approval_id, decision)
        return True
    except WorkbenchError as exc:
        if exc.code in _STALE_CODES:
            return False
        raise


def drive(
    runtime: Any,
    run_id: str,
    *,
    timeout_s: float,
    approve: str = "sandboxed",
    refused: list[str] | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Settle one run; return the final `runtime.inspect` payload."""
    if approve not in ("none", "sandboxed", "readonly"):
        raise ValueError(f"approve must be none, sandboxed or readonly, not {approve!r}")
    refused = refused if refused is not None else []
    deadline = time.monotonic() + timeout_s
    last_seq = 0

    def stream() -> None:
        # By sequence number, not by count: inspect() returns only the last 200
        # events, so a count stops matching after the 200th and the stream just ends.
        nonlocal last_seq
        if on_event is None:
            return
        for event in runtime.events(run_id, last_seq)["events"]:
            on_event(event)
            last_seq = max(last_seq, int(event.get("seq") or 0))

    while True:
        payload = runtime.inspect(run_id)
        stream()
        if payload["run"]["status"] in TERMINAL:
            return payload
        for approval in payload.get("approvals") or []:
            if approval.get("status") != "pending" or approve == "none":
                continue
            tool = approval.get("tool")
            if approval.get("kind") == "screen":
                refused.append("screen: requires a one-time owner press")
            elif approval.get("kind") == "question":
                if _answer(runtime, run_id, approval["id"], "skip"):
                    refused.append(f"question: {approval.get('target') or ''}")
            elif approve == "readonly":
                if _answer(runtime, run_id, approval["id"], "skip"):
                    refused.append(f"{tool}: read-only run")
            elif tool == "git_commit" and not asks_for_commit(str(payload["run"].get("prompt") or "")):
                if _answer(runtime, run_id, approval["id"], "skip"):
                    refused.append("git_commit: the task did not ask for a commit")
            elif approval.get("kind") == "delegate":
                workbench = getattr(runtime, "cfg", {}).get("workbench") or {}
                delegate_cfg = (
                    workbench.get("delegate") or {} if isinstance(workbench, dict) else {}
                )
                auto_approve = (
                    delegate_cfg.get("auto_approve", "ask")
                    if isinstance(delegate_cfg, dict)
                    else "ask"
                )
                target = str(approval.get("target") or "")
                provider = target.split(":", 1)[-1].strip().lower()
                # Unattended runs may hand edits only to helpers the owner listed.
                unattended_writers = (
                    delegate_cfg.get("unattended_writers") or []
                    if isinstance(delegate_cfg, dict)
                    else []
                )
                allowed = auto_approve == "all" or (
                    auto_approve == "read_only"
                    and target.startswith("ask:")
                    and provider not in consent_mod.NEVER_REMEMBERED
                )
                if not allowed and target.startswith("build:") and provider in unattended_writers:
                    allowed = True
                if not allowed and auto_approve == "ask" and target.startswith("ask:"):
                    allowed = consent_mod.granted(
                        getattr(runtime, "cfg", {}) or {},
                        str(payload["run"].get("workspace") or ""),
                        provider,
                    )
                if allowed:
                    _answer(runtime, run_id, approval["id"], True)
                else:
                    detail = (
                        "write delegation requires owner approval"
                        if target.startswith("build:")
                        else f"{provider} needs your approval before the prompt leaves this machine"
                    )
                    if _answer(runtime, run_id, approval["id"], "skip"):
                        refused.append(f"delegate: {detail}")
            # The approval's own record is authoritative. Its event is published a
            # moment after the row exists, and a poll in that gap used to see no
            # `network` flag and grant a shell_run that had asked for the network.
            elif (
                approve == "sandboxed" and approval.get("kind") == "shell" and approval.get("sites")
                and not approval.get("sites_new")
            ):
                # Its only network is the sites the owner listed in config; the proxy holds it to them.
                _answer(runtime, run_id, approval["id"], True)
            elif approval.get("network") or approval.get("kind") == "network":
                if _answer(runtime, run_id, approval["id"], "skip"):
                    refused.append(f"network: {tool}")
            elif approve == "sandboxed" and approval.get("kind") == "gpu":
                # GPU budget extensions must never be auto-granted: the owner
                # must explicitly extend so they know the card is wearing.
                if _answer(runtime, run_id, approval["id"], "skip"):
                    refused.append(f"gpu: {tool}")
            else:
                _answer(runtime, run_id, approval["id"], True)
        waited = getattr(runtime, "paused_s", None)  # the owner's turn on the GPU is not this run's time
        if time.monotonic() > deadline + (waited(run_id) if callable(waited) else 0.0):
            runtime.cancel(run_id, reason=f"timed out after {timeout_s:g}s")
            cancel_deadline = time.monotonic() + 10
            while True:
                final = runtime.inspect(run_id)
                stream()
                if final["run"]["status"] in TERMINAL:
                    final["timed_out"] = True
                    return final
                if time.monotonic() >= cancel_deadline:
                    final["timed_out"] = True
                    final["cancel_pending"] = True
                    return final
                time.sleep(0.05)
        time.sleep(0.05)

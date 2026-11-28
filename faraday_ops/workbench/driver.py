"""Answer a run's approvals without a human, for headless runs and benchmarks.

`approve="sandboxed"` grants every approval except network ones, so a caller
must first have checked that a usable sandbox bounds what a command can reach.
`approve="none"` grants nothing: the run waits, then is cancelled at the timeout.
`approve="readonly"` declines every approval at once ("skip": the model is told and
carries on), so a run can read and answer but never change anything.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

TERMINAL = {"succeeded", "failed", "cancelled"}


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
            if approve == "readonly":
                refused.append(f"{tool}: read-only run")
                runtime.approve(run_id, approval["id"], "skip")
            # The approval's own record is authoritative. Its event is published a
            # moment after the row exists, and a poll in that gap used to see no
            # `network` flag and grant a shell_run that had asked for the network.
            elif approval.get("network") or approval.get("kind") == "network":
                refused.append(f"network: {tool}")
                runtime.approve(run_id, approval["id"], "skip")
            elif approve == "sandboxed" and approval.get("kind") == "gpu":
                # GPU budget extensions must never be auto-granted: the owner
                # must explicitly extend so they know the card is wearing.
                refused.append(f"gpu: {tool}")
                runtime.approve(run_id, approval["id"], "skip")
            else:
                runtime.approve(run_id, approval["id"], True)
        if time.monotonic() > deadline:
            runtime.cancel(run_id)
            final = runtime.inspect(run_id)
            stream()
            return final
        time.sleep(0.05)

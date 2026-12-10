"""The unattended approval driver: what it grants, what it refuses, what it streams."""
from __future__ import annotations

import pytest

from faraday_ops.workbench import driver
from faraday_ops.workbench.errors import WorkbenchError


class FakeRuntime:
    """inspect/events/approve/cancel over a scripted event log."""

    def __init__(self, events, approvals=None, statuses=None):
        self.log = list(events)
        self._approvals = approvals or []
        self._statuses = list(statuses or ["running", "succeeded"])
        self.approved = []
        self.cancelled = False

    def inspect(self, run_id):
        status = self._statuses.pop(0) if len(self._statuses) > 1 else self._statuses[0]
        return {"run": {"status": status}, "events": self.log[-200:], "approvals": self._approvals}

    def events(self, run_id, after=0):
        return {"ok": True, "events": [e for e in self.log if e["seq"] > after][:1000]}

    def approve(self, run_id, approval_id, decision):
        self.approved.append((approval_id, decision))
        return {"ok": True}

    def cancel(self, run_id):
        self.cancelled = True


def _ev(seq, kind="run.delta"):
    return {"seq": seq, "kind": kind, "data": {"text": str(seq)}}


def test_a_network_approval_is_declined_even_when_its_event_has_not_been_published_yet() -> None:
    """The approval row exists before its event does. A driver that learns 'network'
    only from the event approves a shell_run that asked for the network when it
    polls in that gap (kind is 'shell' for both)."""
    pending = {"id": "ap-1", "kind": "shell", "status": "pending", "tool": "shell_run", "network": True}
    runtime = FakeRuntime([], approvals=[pending])
    refused: list[str] = []
    driver.drive(runtime, "run-1", timeout_s=5, approve="sandboxed", refused=refused)
    assert runtime.approved == [("ap-1", "skip")]
    assert refused == ["network: shell_run"]


def test_a_sandboxed_non_network_write_is_granted() -> None:
    pending = {"id": "ap-2", "kind": "write", "status": "pending", "tool": "fs_write", "network": False}
    runtime = FakeRuntime([], approvals=[pending])
    driver.drive(runtime, "run-1", timeout_s=5, approve="sandboxed")
    assert runtime.approved == [("ap-2", True)]


def test_on_event_sees_every_event_once_in_order_past_the_200_event_window() -> None:
    """inspect() returns only the last 200 events, so counting them stops the stream
    for good after the 200th (a long run's JSONL and streamed text just ended)."""
    runtime = FakeRuntime([_ev(i) for i in range(1, 451)], statuses=["running", "running", "succeeded"])
    seen: list[int] = []
    driver.drive(runtime, "run-1", timeout_s=5, approve="none", on_event=lambda e: seen.append(e["seq"]))
    assert seen == list(range(1, 451))


def test_readonly_declines_every_approval() -> None:
    pending = {"id": "ap-3", "kind": "write", "status": "pending", "tool": "fs_write", "network": False}
    runtime = FakeRuntime([], approvals=[pending])
    refused: list[str] = []
    driver.drive(runtime, "run-1", timeout_s=5, approve="readonly", refused=refused)
    assert runtime.approved == [("ap-3", "skip")] and refused == ["fs_write: read-only run"]


def test_an_unknown_mode_is_rejected() -> None:
    with pytest.raises(ValueError):
        driver.drive(FakeRuntime([]), "run-1", timeout_s=1, approve="all")


class StaleApproveRuntime(FakeRuntime):
    """approve always raises a stale/used/expired WorkbenchError."""

    def __init__(self, events, approvals=None, statuses=None, error=None):
        super().__init__(events, approvals=approvals, statuses=statuses)
        self._error = error

    def approve(self, run_id, approval_id, decision):
        raise self._error


def test_a_stale_approval_does_not_end_the_run() -> None:
    """A stale approval (409 approval_stale) must not crash the driver; it should
    keep polling until the run reaches a terminal status."""
    pending = {"id": "ap-stale", "kind": "write", "status": "pending", "tool": "fs_write", "network": False}
    runtime = StaleApproveRuntime(
        [],
        approvals=[pending],
        statuses=["running", "succeeded"],
        error=WorkbenchError(409, "approval_stale", "the run is no longer waiting for this approval"),
    )
    payload = driver.drive(runtime, "run-1", timeout_s=5, approve="sandboxed")
    assert payload["run"]["status"] == "succeeded"


def test_an_expired_approval_does_not_end_the_run() -> None:
    """An expired approval (410 approval_expired) must not crash the driver."""
    pending = {"id": "ap-expired", "kind": "write", "status": "pending", "tool": "fs_write", "network": False}
    runtime = StaleApproveRuntime(
        [],
        approvals=[pending],
        statuses=["running", "succeeded"],
        error=WorkbenchError(410, "approval_expired", "the approval has expired"),
    )
    payload = driver.drive(runtime, "run-1", timeout_s=5, approve="sandboxed")
    assert payload["run"]["status"] == "succeeded"


def test_a_stale_network_approval_adds_no_refusal() -> None:
    """When a stale network approval is answered, the driver must not add a refusal
    line because the approval was never actually granted."""
    pending = {"id": "ap-net-stale", "kind": "shell", "status": "pending", "tool": "shell_run", "network": True}
    runtime = StaleApproveRuntime(
        [],
        approvals=[pending],
        statuses=["running", "succeeded"],
        error=WorkbenchError(409, "approval_stale", "the run is no longer waiting for this approval"),
    )
    refused: list[str] = []
    driver.drive(runtime, "run-1", timeout_s=5, approve="sandboxed", refused=refused)
    assert refused == []


def test_other_workbench_errors_still_raise() -> None:
    """A non-stale WorkbenchError (e.g. 500) must propagate out of drive."""
    pending = {"id": "ap-500", "kind": "write", "status": "pending", "tool": "fs_write", "network": False}
    runtime = StaleApproveRuntime(
        [],
        approvals=[pending],
        statuses=["running", "succeeded"],
        error=WorkbenchError(500, "boom", "x"),
    )
    with pytest.raises(WorkbenchError):
        driver.drive(runtime, "run-1", timeout_s=5, approve="sandboxed")

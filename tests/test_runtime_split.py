"""K1: the owner-facing controls live in runtime_controls, not runtime.py.

K2: the approval and ask-the-owner methods live in runtime_approvals, not runtime.py.

K3: the budget, retry, finish and lease methods live in runtime_budget, not runtime.py.

K4: the tool-running and claim-check methods live in runtime_tooling, not runtime.py.
"""

from __future__ import annotations

from pathlib import Path

from faraday_ops.workbench.runtime import AgentRuntime
from faraday_ops.workbench.runtime_approvals import _ApprovalsMixin
from faraday_ops.workbench.runtime_budget import _BudgetMixin
from faraday_ops.workbench.runtime_controls import _ControlsMixin
from faraday_ops.workbench.runtime_tooling import _ToolingMixin

MOVED_METHODS = [
    "inspect",
    "events",
    "stream_events",
    "rollback_preview",
    "rollback",
    "_rollback_target",
    "review",
    "_copy_of",
    "folder_of",
    "_both_folders",
    "copy",
    "copy_bring",
    "copy_drop",
    "cancel",
    "approve",
    "_clear_screen_approval",
    "_pending",
    "answer",
    "steer",
    "_refuse_private",
    "_owner_text",
    "_take_steering",
    "sandbox_mode",
    "_require_sandbox",
    "sandbox_state",
    "limits",
]

MOVED_APPROVAL_METHODS = [
    "_approval_wait",
    "_waiting_note",
    "_waiting_for_owner",
    "_take_gpu_back",
    "_proposal",
    "_keep_proposal",
    "_ask_owner",
    "_ask_owner_now",
    "_site_limits",
    "_request_approval",
    "_request_approval_now",
    "_publish_tool",
]


def test_runtime_py_is_at_most_3570_lines_after_k1():
    runtime_py = Path(__file__).resolve().parents[1] / "faraday_ops" / "workbench" / "runtime.py"
    assert len(runtime_py.read_text().splitlines()) <= 3570


def test_the_controls_methods_live_in_runtime_controls():
    for name in MOVED_METHODS:
        assert name not in AgentRuntime.__dict__, f"{name} is still defined on AgentRuntime"
        assert getattr(AgentRuntime, name) is getattr(_ControlsMixin, name), (
            f"{name} does not resolve to the _ControlsMixin method"
        )


def test_runtime_py_is_at_most_3060_lines_after_k2():
    runtime_py = Path(__file__).resolve().parents[1] / "faraday_ops" / "workbench" / "runtime.py"
    assert len(runtime_py.read_text().splitlines()) <= 3060


def test_the_approvals_methods_live_in_runtime_approvals():
    for name in MOVED_APPROVAL_METHODS:
        assert name not in AgentRuntime.__dict__, f"{name} is still defined on AgentRuntime"
        assert getattr(AgentRuntime, name) is getattr(_ApprovalsMixin, name), (
            f"{name} does not resolve to the _ApprovalsMixin method"
        )


MOVED_BUDGET_METHODS = [
    "_mood",
    "_delta",
    "_stop_for_budget",
    "_stop_for_gpu_budget",
    "_gpu_minutes_used",
    "_effective_cap",
    "_request_gpu_extend",
    "_wait_for_gpu_approval",
    "_spent_s",
    "_warn_budget",
    "_budget_blocked",
    "_settle_budget",
    "_wrap_up",
    "_model_retry_delays",
    "_chat_with_retry",
    "_finish",
    "_take_lease_again",
    "_release_lease",
    "_expired",
]


def test_runtime_py_is_at_most_2530_lines_after_k3():
    runtime_py = Path(__file__).resolve().parents[1] / "faraday_ops" / "workbench" / "runtime.py"
    assert len(runtime_py.read_text().splitlines()) <= 2530


def test_the_budget_methods_live_in_runtime_budget():
    for name in MOVED_BUDGET_METHODS:
        assert name not in AgentRuntime.__dict__, f"{name} is still defined on AgentRuntime"
        assert getattr(AgentRuntime, name) is getattr(_BudgetMixin, name), (
            f"{name} does not resolve to the _BudgetMixin method"
        )


MOVED_TOOLING_METHODS = [
    "_skill_catalogue",
    "_tool_hook",
    "_subagent",
    "_summariser",
    "_execute_tool",
    "_no_such_tool",
    "_note_source",
    "_claims_unchanged",
    "_unlooked",
    "_unused",
    "_made_up",
    "_where_it_is",
    "_set_status",
    "_set_approval",
    "paused_s",
]


def test_runtime_py_is_at_most_1999_lines_after_k4():
    runtime_py = Path(__file__).resolve().parents[1] / "faraday_ops" / "workbench" / "runtime.py"
    assert len(runtime_py.read_text().splitlines()) <= 1999


def test_the_tooling_methods_live_in_runtime_tooling():
    for name in MOVED_TOOLING_METHODS:
        assert name not in AgentRuntime.__dict__, f"{name} is still defined on AgentRuntime"
        assert getattr(AgentRuntime, name) is getattr(_ToolingMixin, name), (
            f"{name} does not resolve to the _ToolingMixin method"
        )
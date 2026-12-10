"""K1: the owner-facing controls live in runtime_controls, not runtime.py."""

from __future__ import annotations

from pathlib import Path

from faraday_ops.workbench.runtime import AgentRuntime
from faraday_ops.workbench.runtime_controls import _ControlsMixin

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


def test_runtime_py_is_at_most_3570_lines_after_k1():
    runtime_py = Path(__file__).resolve().parents[1] / "faraday_ops" / "workbench" / "runtime.py"
    assert len(runtime_py.read_text().splitlines()) <= 3570


def test_the_controls_methods_live_in_runtime_controls():
    for name in MOVED_METHODS:
        assert name not in AgentRuntime.__dict__, f"{name} is still defined on AgentRuntime"
        assert getattr(AgentRuntime, name) is getattr(_ControlsMixin, name), (
            f"{name} does not resolve to the _ControlsMixin method"
        )

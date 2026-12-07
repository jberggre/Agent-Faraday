"""Unattended runs hand file edits only to the helpers the owner listed."""
from __future__ import annotations

import copy
import io
from pathlib import Path
from typing import Any

import pytest

from faraday_ops.workbench import delegate, driver
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_delegate import _cfg, _plan_in_config_order
from test_workbench_runtime import make_runtime, wait_for


def _unattended_cfg(*, auto_approve: str = "ask", unattended_writers: list[str] | None = None) -> dict[str, Any]:
    """Build a cfg with unattended flag and optional writers list."""
    cfg = _cfg(auto_approve=auto_approve)
    cfg["workbench"]["runtime"] = {"unattended": True}
    if unattended_writers is not None:
        cfg["workbench"]["delegate"]["unattended_writers"] = unattended_writers
    return cfg


def test_unattended_run_with_no_list_has_no_writers(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unattended cfg with an empty list gives delegate.writers(cfg) == []."""
    _plan_in_config_order(monkeypatch)
    cfg = _unattended_cfg(unattended_writers=[])
    assert delegate.writers(cfg) == []


def test_unattended_run_only_routes_to_listed_writers(monkeypatch: pytest.MonkeyPatch) -> None:
    """With list ["copilot"] and both copilot and claude configured as writers, choose returns only copilot."""
    _plan_in_config_order(monkeypatch)
    cfg = _unattended_cfg(unattended_writers=["copilot"])
    # Add both providers to the config
    cfg["offload"]["providers"] = [
        {"name": "copilot", "mode": "batch", "command": ["assistant", "{prompt}"], "read_only": False, "family": "copilot"},
        {"name": "claude", "mode": "batch", "command": ["assistant", "{prompt}"], "read_only": False, "family": "claude"},
    ]
    cfg["offload"]["chain"] = ["copilot", "claude"]
    result = delegate.choose(cfg, ["write"], None, "implement")
    assert result == ["copilot"]


def test_attended_run_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same cfg without the unattended flag still finds claude eligible."""
    _plan_in_config_order(monkeypatch)
    cfg = _cfg(auto_approve="ask")
    # Add both providers to the config
    cfg["offload"]["providers"] = [
        {"name": "copilot", "mode": "batch", "command": ["assistant", "{prompt}"], "read_only": False, "family": "copilot"},
        {"name": "claude", "mode": "batch", "command": ["assistant", "{prompt}"], "read_only": False, "family": "claude"},
    ]
    cfg["offload"]["chain"] = ["copilot", "claude"]
    result = delegate.choose(cfg, ["write"], None, "implement")
    assert "claude" in result


def test_read_only_delegation_is_unchanged_when_unattended(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read-only delegation (need without "write") is unchanged when unattended."""
    _plan_in_config_order(monkeypatch)
    cfg = _unattended_cfg(unattended_writers=[])
    # Add a read-only provider
    cfg["offload"]["providers"] = [
        {"name": "reader", "mode": "batch", "command": ["assistant", "{prompt}"], "read_only": True, "family": "reader"},
    ]
    cfg["offload"]["chain"] = ["reader"]
    result = delegate.choose(cfg, [], None)
    assert result == ["reader"]


def test_driver_approves_a_listed_writer_and_refuses_others() -> None:
    """With list ["copilot"], build:copilot is approved, and build:claude is refused."""
    cfg = _unattended_cfg(unattended_writers=["copilot"])
    
    class _ApprovalRuntime:
        def __init__(self, cfg: dict[str, Any], target: str) -> None:
            self.cfg = cfg
            self.approved: list[tuple[str, Any]] = []
            self.approvals = [
                {
                    "id": "approval-1",
                    "kind": "delegate",
                    "target": target,
                    "tool": "delegate",
                    "status": "pending",
                    "network": False,
                }
            ]
            self.statuses = ["running", "succeeded"]

        def inspect(self, _run_id: str) -> dict[str, Any]:
            status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            return {"run": {"status": status}, "events": [], "approvals": self.approvals}

        def events(self, _run_id: str, _after: int = 0) -> dict[str, Any]:
            return {"events": []}

        def approve(self, _run_id: str, approval_id: str, decision: Any) -> None:
            self.approved.append((approval_id, decision))

        def cancel(self, _run_id: str) -> None:
            raise AssertionError("unexpected timeout")

    # Test build:copilot is approved
    runtime = _ApprovalRuntime(cfg, "build:copilot")
    rejected: list[str] = []
    driver.drive(runtime, "run-1", timeout_s=1, approve="sandboxed", refused=rejected)
    assert runtime.approved == [("approval-1", True)]
    assert rejected == []

    # Test build:claude is refused
    runtime = _ApprovalRuntime(cfg, "build:claude")
    rejected = []
    driver.drive(runtime, "run-1", timeout_s=1, approve="sandboxed", refused=rejected)
    assert runtime.approved == [("approval-1", "skip")]
    assert len(rejected) == 1
    assert "write delegation requires owner approval" in rejected[0]


def test_headless_marks_the_run_unattended_without_changing_the_callers_cfg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runtime a headless run builds sees unattended=True; the caller's cfg is left as it was."""
    from faraday_ops import headless
    from faraday_ops.workbench.errors import WorkbenchError

    seen: dict[str, Any] = {}

    class StopAtStart:
        def __init__(self, cfg: dict[str, Any], **_kwargs: Any) -> None:
            seen["cfg"] = cfg

        def start(self, _request: Any) -> dict[str, Any]:
            raise WorkbenchError(400, "stopped", "stopped by the test")

    monkeypatch.setattr(headless, "AgentRuntime", StopAtStart)
    caller = _cfg(auto_approve="ask")
    caller["workbench"]["workspaces"] = {"roots": [str(tmp_path)]}
    before = copy.deepcopy(caller)
    headless.run_headless(
        caller, "hello", str(tmp_path), approve="none", out=io.StringIO(), store_path=tmp_path / "wb.db"
    )
    assert seen["cfg"]["workbench"]["runtime"]["unattended"] is True
    assert caller == before


def test_unattended_prompt_drops_the_delegate_first_rule(tmp_path: Path) -> None:
    """An unattended run with an empty list gets a system prompt that has "No helper that can write" and not "CRITICAL DELEGATION RULE"."""
    cfg = _unattended_cfg(unattended_writers=[])
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(text="ok")], cfg=cfg
    )
    started = runtime.start(RunRequest("hello", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    system_prompt = fake.calls[0]["messages"][0]["content"]
    assert "No helper that can write" in system_prompt
    assert "CRITICAL DELEGATION RULE" not in system_prompt


def test_unattended_fallback_tries_next_listed_writer_without_project_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In an unattended run, a failed listed writer falls back to the next listed writer without prior consent."""
    from faraday_ops import offload as offload_mod, session as session_mod
    from faraday_ops.workbench.tools import ToolContext, ToolRegistry

    _plan_in_config_order(monkeypatch)
    cfg = _unattended_cfg(unattended_writers=["copilot", "opencode"])
    cfg["offload"]["providers"] = [
        {"name": "copilot", "mode": "batch", "command": ["assistant", "{prompt}"], "read_only": False, "family": "copilot"},
        {"name": "opencode", "mode": "batch", "command": ["assistant", "{prompt}"], "read_only": False, "family": "opencode"},
        {"name": "claude", "mode": "batch", "command": ["assistant", "{prompt}"], "read_only": False, "family": "claude"},
    ]
    cfg["offload"]["chain"] = ["copilot", "opencode", "claude"]
    tried: list[str] = []

    def fake_run(_cfg: dict[str, Any], name: str, _prompt: str, **_kwargs: Any) -> dict[str, Any]:
        tried.append(name)
        if len(tried) == 1:
            return {"ok": False, "reason": "exceeded monthly quota"}
        return {"ok": True, "stdout": f"done by {name}"}

    monkeypatch.setattr(offload_mod, "run", fake_run)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ctx = ToolContext(workspace, session_mod.Session(mode="build", perms="auto"), cfg=cfg)
    result = ToolRegistry().call("delegate", {"prompt": "fix bug", "need": ["write"]}, ctx)
    assert result.ok is True
    assert len(tried) == 2
    assert set(tried) == {"copilot", "opencode"}


def test_test_run_uses_longer_timeout_than_default_60s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """test_run uses workbench.runtime.test_timeout_s (default >= 240s) instead of the 60s tool default."""
    from faraday_ops import session as session_mod
    from faraday_ops.workbench import tools as tools_mod
    from faraday_ops.workbench.tools import ToolContext, ToolRegistry, ToolResult

    seen: list[float] = []

    def fake_run_argv(ctx: ToolContext, _argv: list[str], **_kwargs: Any) -> ToolResult:
        seen.append(ctx.timeout_s)
        return ToolResult(True, output="ok")

    monkeypatch.setattr(tools_mod, "_run_argv", fake_run_argv)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ctx_default = ToolContext(workspace, session_mod.Session(mode="build", perms="auto"), timeout_s=60.0, cfg={})
    res1 = ToolRegistry().call("test_run", {"check": "pytest"}, ctx_default)
    assert res1.ok is True
    assert seen[-1] >= 240.0

    ctx_cfg = ToolContext(
        workspace,
        session_mod.Session(mode="build", perms="auto"),
        timeout_s=60.0,
        cfg={"workbench": {"runtime": {"test_timeout_s": 300}}},
    )
    res2 = ToolRegistry().call("test_run", {"check": "pytest"}, ctx_cfg)
    assert res2.ok is True
    assert seen[-1] == 300.0
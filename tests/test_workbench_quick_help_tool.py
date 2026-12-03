"""Tests for faraday_ops.workbench.tools._quick_help."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from faraday_ops.offload import Provider
from faraday_ops.session import Session
from faraday_ops.workbench import tools
from faraday_ops.workbench.tools import ToolContext, ToolError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_provider(name: str, read_only: bool = False) -> Provider:
    return Provider(
        name=name,
        mode="batch",
        command=("echo",),
        read_only=read_only,
    )


def _make_cfg(
    providers: dict[str, Provider] | None = None,
    states_rows: list[dict[str, Any]] | None = None,
    order: dict[str, list[str]] | None = None,
    timeout_s: float | None = None,
) -> dict[str, Any]:
    """Build a minimal cfg dict with optional overrides."""
    cfg: dict[str, Any] = {
        "offload": {
            "providers": [
                {"name": n, "mode": "batch", "command": ("echo",), "read_only": p.read_only}
                for n, p in (providers or {}).items()
            ],
        },
    }
    if order is not None:
        cfg.setdefault("workbench", {})["quick_help"] = {"order": order}
    if timeout_s is not None:
        cfg.setdefault("workbench", {})["quick_help"]["timeout_s"] = timeout_s
    return cfg


def _make_states_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure every row has a 'reason' key."""
    result: list[dict[str, Any]] = []
    for row in rows:
        r = dict(row)
        if "reason" not in r:
            r["reason"] = ""
        result.append(r)
    return result


def _context(tmp_path: Path, cfg: dict[str, Any] | None = None) -> ToolContext:
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    return ToolContext(
        workspace,
        Session(perms="manual"),
        cfg=cfg or {},
    )


# ---------------------------------------------------------------------------
# 1. rotation: plan returns (["h1","h2"], []); fake run gives h1 fail then h2 success
# ---------------------------------------------------------------------------

def test_rotation(monkeypatch, tmp_path):
    providers = {
        "h1": _make_provider("h1", read_only=True),
        "h2": _make_provider("h2", read_only=True),
    }

    cfg = _make_cfg(providers=providers, order={"search": ["h1", "h2"]})
    ctx = _context(tmp_path, cfg)

    # Mock plan to return both helpers
    monkeypatch.setattr("faraday_ops.workbench.quick_help.plan", lambda c, k: (["h1", "h2"], []))

    # Track which helper was called and what cwd it received
    call_log: list[dict[str, Any]] = []

    def fake_run(run_cfg, name, question, **kw):
        call_log.append({"name": name, "cwd": kw.get("cwd"), "timeout_s": kw.get("timeout_s")})
        if name == "h1":
            return {"ok": False, "reason": "quota"}
        return {"ok": True, "stdout": "hi", "usage": None}

    monkeypatch.setattr("faraday_ops.workbench.tools.offload_mod.run", fake_run)

    # Mock consent to grant both helpers (first is auto-granted, second needs consent)
    monkeypatch.setattr("faraday_ops.workbench.consent.granted", lambda cfg, key, name: True)

    result = tools._quick_help(ctx, {"question": "what is 2+2?", "kind": "search"})
    assert result.ok is True
    assert "answered by h2" in result.output
    assert result.data["provider"] == "h2"
    assert result.data["kind"] == "search"
    assert "duration_ms" in result.data
    assert len(call_log) == 2
    assert call_log[0]["name"] == "h1"
    assert call_log[1]["name"] == "h2"


# ---------------------------------------------------------------------------
# 2. nothing ready: plan returns ([], [...]) -> ToolError; fake run never called
# ---------------------------------------------------------------------------

def test_nothing_ready(monkeypatch, tmp_path):
    providers = {
        "a": _make_provider("a", read_only=True),
    }

    cfg = _make_cfg(providers=providers, order={"search": ["a", "b"]})
    ctx = _context(tmp_path, cfg)

    monkeypatch.setattr("faraday_ops.workbench.quick_help.plan", lambda c, k: ([], [("a", "resting until 18:00"), ("b", "not configured")]))

    run_called = False

    def fake_run(*a, **kw):
        nonlocal run_called
        run_called = True
        return {"ok": False, "reason": "never"}

    monkeypatch.setattr("faraday_ops.workbench.tools.offload_mod.run", fake_run)

    with pytest.raises(ToolError) as exc_info:
        tools._quick_help(ctx, {"question": "what?", "kind": "search"})
    err_text = str(exc_info.value).lower()
    assert "a: resting until 18:00" in err_text
    assert "b: not configured" in err_text
    assert run_called is False


# ---------------------------------------------------------------------------
# 3. private: ToolContext(..., private=True) -> ToolError containing "private"
# ---------------------------------------------------------------------------

def test_private_refusal(monkeypatch, tmp_path):
    providers = {
        "h1": _make_provider("h1", read_only=True),
    }

    cfg = _make_cfg(providers=providers, order={"search": ["h1"]})
    tmpdir = tmp_path
    workspace = tmpdir / "workspace"
    workspace.mkdir(exist_ok=True)
    ctx = ToolContext(
        workspace,
        Session(perms="manual"),
        cfg=cfg,
        private=True,
    )

    monkeypatch.setattr("faraday_ops.workbench.quick_help.plan", lambda c, k: (["h1"], []))

    with pytest.raises(ToolError) as exc_info:
        tools._quick_help(ctx, {"question": "what?", "kind": "search"})
    assert "private" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# 4. folder: fake run records its cwd kwarg; cwd != workspace; inside tempfile.gettempdir(); exists and empty while running; gone after
# ---------------------------------------------------------------------------

def test_folder_created_and_cleaned(monkeypatch, tmp_path):
    providers = {
        "h1": _make_provider("h1", read_only=True),
    }

    cfg = _make_cfg(providers=providers, order={"search": ["h1"]})
    ctx = _context(tmp_path, cfg)

    monkeypatch.setattr("faraday_ops.workbench.quick_help.plan", lambda c, k: (["h1"], []))

    cwd_recorded: str | None = None

    def fake_run(run_cfg, name, question, **kw):
        nonlocal cwd_recorded
        cwd_recorded = kw.get("cwd")
        # Verify folder exists and is empty while "running"
        assert cwd_recorded is not None
        assert os.path.isdir(cwd_recorded)
        assert os.listdir(cwd_recorded) == []
        return {"ok": True, "stdout": "done", "usage": None}

    monkeypatch.setattr("faraday_ops.workbench.tools.offload_mod.run", fake_run)

    result = tools._quick_help(ctx, {"question": "what?", "kind": "search"})
    assert result.ok is True

    # After the call, folder should be gone
    assert cwd_recorded is not None
    assert not os.path.exists(cwd_recorded), f"folder {cwd_recorded} still exists after the call"


# ---------------------------------------------------------------------------
# 5. bad arguments -> ToolError: kind "chat"; empty question; question of 4001 characters
# ---------------------------------------------------------------------------

def test_bad_kind(monkeypatch, tmp_path):
    ctx = _context(tmp_path, {})
    with pytest.raises(ToolError) as exc_info:
        tools._quick_help(ctx, {"question": "what?", "kind": "chat"})
    assert "kind" in str(exc_info.value).lower() or "chat" in str(exc_info.value).lower()


def test_empty_question(monkeypatch, tmp_path):
    ctx = _context(tmp_path, {})
    with pytest.raises(ToolError) as exc_info:
        tools._quick_help(ctx, {"question": "", "kind": "search"})
    assert "question" in str(exc_info.value).lower() or "empty" in str(exc_info.value).lower()


def test_question_too_long(monkeypatch, tmp_path):
    ctx = _context(tmp_path, {})
    with pytest.raises(ToolError) as exc_info:
        tools._quick_help(ctx, {"question": "x" * 4001, "kind": "search"})
    assert "question" in str(exc_info.value).lower() or "4000" in str(exc_info.value)


# ---------------------------------------------------------------------------
# 6. timeout: cfg workbench.quick_help.timeout_s = 7 -> fake run receives 7; no config -> 120
# ---------------------------------------------------------------------------

def test_timeout_configured(monkeypatch, tmp_path):
    providers = {
        "h1": _make_provider("h1", read_only=True),
    }

    cfg = _make_cfg(providers=providers, order={"search": ["h1"]}, timeout_s=7)
    ctx = _context(tmp_path, cfg)

    monkeypatch.setattr("faraday_ops.workbench.quick_help.plan", lambda c, k: (["h1"], []))

    timeout_received: float | None = None

    def fake_run(run_cfg, name, question, **kw):
        nonlocal timeout_received
        timeout_received = kw.get("timeout_s")
        return {"ok": True, "stdout": "done", "usage": None}

    monkeypatch.setattr("faraday_ops.workbench.tools.offload_mod.run", fake_run)

    tools._quick_help(ctx, {"question": "what?", "kind": "search"})
    assert timeout_received == 7


def test_timeout_default(monkeypatch, tmp_path):
    providers = {
        "h1": _make_provider("h1", read_only=True),
    }

    cfg = _make_cfg(providers=providers, order={"search": ["h1"]})
    ctx = _context(tmp_path, cfg)

    monkeypatch.setattr("faraday_ops.workbench.quick_help.plan", lambda c, k: (["h1"], []))

    timeout_received: float | None = None

    def fake_run(run_cfg, name, question, **kw):
        nonlocal timeout_received
        timeout_received = kw.get("timeout_s")
        return {"ok": True, "stdout": "done", "usage": None}

    monkeypatch.setattr("faraday_ops.workbench.tools.offload_mod.run", fake_run)

    tools._quick_help(ctx, {"question": "what?", "kind": "search"})
    assert timeout_received == 120


# ---------------------------------------------------------------------------
# 7. unit test of quick_help.timeout_s(cfg) returning 120.0 by default and the configured number (float)
# ---------------------------------------------------------------------------

def test_timeout_s_default():
    from faraday_ops.workbench import quick_help as qh_mod
    cfg: dict[str, Any] = {}
    result = qh_mod.timeout_s(cfg)
    assert result == 120.0


def test_timeout_s_configured():
    from faraday_ops.workbench import quick_help as qh_mod
    cfg = {"workbench": {"quick_help": {"timeout_s": 45}}}
    result = qh_mod.timeout_s(cfg)
    assert result == 45.0


def test_a_backup_helper_is_asked_only_if_already_allowed_in_this_project(monkeypatch, tmp_path):
    cfg = _make_cfg(providers={"h1": _make_provider("h1", True), "h2": _make_provider("h2", True)})
    ctx = _context(tmp_path, cfg)
    monkeypatch.setattr("faraday_ops.workbench.quick_help.plan", lambda c, k: (["h1", "h2"], []))
    asked: list[str] = []

    def fake_run(run_cfg, name, question, **kw):
        asked.append(name)
        return {"ok": False, "reason": "quota"}

    monkeypatch.setattr("faraday_ops.workbench.tools.offload_mod.run", fake_run)
    monkeypatch.setattr("faraday_ops.workbench.consent.granted", lambda cfg, key, name: False)

    result = tools._quick_help(ctx, {"question": "q", "kind": "answer"})

    assert result.ok is False
    assert asked == ["h1"]  # the approved helper only; h2 was never allowed here


def test_a_helper_that_can_write_files_is_never_planned(monkeypatch):
    from faraday_ops.workbench import quick_help

    providers = {"writer": _make_provider("writer", read_only=False), "reader": _make_provider("reader", read_only=True)}
    monkeypatch.setattr("faraday_ops.offload.providers", lambda cfg: providers)
    monkeypatch.setattr(
        "faraday_ops.offload.helper_states",
        lambda cfg: [{"name": "writer", "state": "ready", "reason": ""}, {"name": "reader", "state": "ready", "reason": ""}],
    )
    cfg = {"workbench": {"quick_help": {"order": {"answer": ["writer", "reader"]}}}}

    usable, skipped = quick_help.plan(cfg, "answer")

    assert usable == ["reader"]
    assert skipped == [("writer", "can write files; not used for quick help")]

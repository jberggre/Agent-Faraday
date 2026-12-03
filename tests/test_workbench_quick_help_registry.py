from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from faraday_ops import session
from faraday_ops.workbench import consent
from faraday_ops.workbench.tools import (
    ToolContext,
    ToolError,
    ToolPreview,
    ToolRegistry,
)


def _cfg() -> dict[str, Any]:
    providers = [
        {
            "name": name,
            "mode": mode,
            "command": ["assistant", "{prompt}"],
            "read_only": read_only,
            "family": name,
            "capabilities": ["code"],
        }
        for name, mode, read_only in (
            ("h1", "batch", True),
            ("h2", "batch", True),
        )
    ]
    return {
        "offload": {"enabled": True, "chain": [p["name"] for p in providers], "providers": providers},
        "workbench": {},
    }


def _context(tmp_path: Path, cfg: dict[str, Any] | None = None) -> ToolContext:
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    return ToolContext(
        workspace,
        session.Session(perms="manual"),
        cfg=cfg or _cfg(),
    )


def _plan_mock(monkeypatch: pytest.MonkeyPatch, names: list[str], skipped: list[tuple[str, str]]) -> None:
    """Monkey-patch faraday_ops.workbench.quick_help.plan."""
    import faraday_ops.workbench.quick_help as qh_mod

    def fake_plan(cfg: Any, kind: str):
        return (names, skipped)

    monkeypatch.setattr(qh_mod, "plan", fake_plan)


class TestQuickHelpRegistryPreview:
    """Tests for ToolRegistry.preview with quick_help."""

    def test_preview_returns_delegate_action_with_target_and_diff(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cfg = _cfg()
        _plan_mock(monkeypatch, ["h1", "h2"], [])
        ctx = _context(tmp_path, cfg)
        registry = ToolRegistry()
        preview = registry.preview("quick_help", {"question": "q", "kind": "search"}, ctx)
        assert isinstance(preview, ToolPreview)
        assert preview.action == "delegate"
        assert preview.target == "ask:h1"
        assert "q" in preview.diff

    def test_preview_private_raises_tool_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cfg = _cfg()
        _plan_mock(monkeypatch, ["h1"], [])
        workspace = tmp_path / "workspace"
        workspace.mkdir(exist_ok=True)
        ctx = ToolContext(
            workspace,
            session.Session(perms="manual"),
            cfg=cfg,
            private=True,
        )
        registry = ToolRegistry()
        with pytest.raises(ToolError) as exc_info:
            registry.preview("quick_help", {"question": "q", "kind": "search"}, ctx)
        assert "private" in str(exc_info.value).lower()


class TestQuickHelpRegistryCall:
    """Tests for ToolRegistry.call with quick_help."""

    def test_call_succeeds_with_first_ready_helper(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cfg = _cfg()
        _plan_mock(monkeypatch, ["h1", "h2"], [])
        ctx = _context(tmp_path, cfg)

        # Grant consent for h2 (the one that will succeed)
        consent.grant(cfg, str(ctx.workspace.resolve()), "h2")

        call_log: list[dict[str, Any]] = []

        def fake_run(run_cfg: dict[str, Any], name: str, question: str, **kwargs: Any) -> dict[str, Any]:
            call_log.append({"name": name, "question": question, "cwd": kwargs.get("cwd")})
            if name == "h1":
                return {"ok": False, "reason": "quota", "stdout": ""}
            return {"ok": True, "stdout": "hi", "reason": ""}

        import faraday_ops.workbench.tools as tools_mod
        monkeypatch.setattr(tools_mod.offload_mod, "run", fake_run)

        result = ToolRegistry().call("quick_help", {"question": "q", "kind": "search"}, ctx)
        assert result.ok is True
        assert "answered by h2" in result.output
        assert result.data["provider"] == "h2"
        assert result.data["kind"] == "search"
        assert "duration_ms" in result.data

    def test_call_raises_tool_error_when_no_helpers_ready(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cfg = _cfg()
        _plan_mock(monkeypatch, [], [("a", "resting until 18:00"), ("b", "not configured")])
        ctx = _context(tmp_path, cfg)

        call_log: list[str] = []
        import faraday_ops.workbench.tools as tools_mod
        monkeypatch.setattr(tools_mod.offload_mod, "run", lambda *a, **kw: (call_log.append("called"), {"ok": False, "reason": "", "stdout": ""})[1])

        result = ToolRegistry().call("quick_help", {"question": "q", "kind": "search"}, ctx)
        assert result.ok is False
        err = result.error
        assert "a" in err and "resting until 18:00" in err
        assert "b" in err and "not configured" in err
        assert call_log == []

    def test_tool_definitions_include_quick_help_function(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cfg = _cfg()
        registry = ToolRegistry()
        defs = registry.tool_definitions(cfg)
        names = {item["function"]["name"] for item in defs}
        assert "quick_help" in names

        # Find the quick_help definition
        qh_def = next(item for item in defs if item["function"]["name"] == "quick_help")
        params = qh_def["function"]["parameters"]
        props = params.get("properties", {})
        assert "question" in props
        assert "kind" in props
        kind_enum = props["kind"].get("enum", [])
        assert set(kind_enum) == {"answer", "search", "code"}

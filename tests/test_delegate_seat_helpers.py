"""A position's own helper list (the Team view) narrows who a delegation may reach."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from faraday_ops import router, session
from faraday_ops.workbench import delegate, tools_delegate
from faraday_ops.workbench.tools import ToolContext, ToolError


def _cfg() -> dict[str, Any]:
    providers = [
        {
            "name": name,
            "mode": "batch",
            "command": ["assistant", "{prompt}"],
            "read_only": True,
            "family": name,
            "capabilities": ["code", "text"],
        }
        for name in ("alpha", "qwen", "gamma")
    ]
    return {
        "offload": {"enabled": True, "chain": [p["name"] for p in providers], "providers": providers},
        "workbench": {"delegate": {"enabled": True}},
    }


@pytest.fixture(autouse=True)
def _no_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(router, "load_routing", lambda *_a, **_k: {"order": [], "disabled": [], "roles": {}})


def test_allowed_leaves_out_every_other_helper() -> None:
    assert delegate.choose(_cfg(), [], None, allowed=["qwen"]) == ["qwen"]
    with pytest.raises(ToolError, match=r"not a helper of this position \(Team\)"):
        delegate.choose(_cfg(), [], "alpha", allowed=["qwen"])


def test_no_list_means_no_limit() -> None:
    assert delegate.choose(_cfg(), [], None, allowed=[]) == ["alpha", "qwen", "gamma"]
    assert delegate.choose(_cfg(), [], None, allowed=None) == ["alpha", "qwen", "gamma"]


def test_the_preview_says_who_and_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        router, "load_routing", lambda *_a, **_k: {"order": [], "disabled": ["gamma"], "roles": {"review": ["qwen", "gamma"]}}
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ctx = ToolContext(workspace, session.Session(perms="manual"), cfg=_cfg())
    preview = tools_delegate._delegate_preview(ctx, {"prompt": "look at this", "task": "review"})
    assert preview.target == "ask:qwen"
    assert (
        "Reviews code: qwen (1st on your list). Skipped: alpha (off for Reviews code in the roster), "
        "gamma (disabled in routing.json)."
    ) in preview.diff


def test_the_preview_honours_the_position(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ctx = ToolContext(workspace, session.Session(perms="manual"), cfg=_cfg(), seat_helpers=("gamma",))
    preview = tools_delegate._delegate_preview(ctx, {"prompt": "look at this"})
    assert preview.target == "ask:gamma"
    assert "Skipped: alpha (not a helper of this position (Team)), qwen (not a helper" in preview.diff


def test_a_seats_delegate_list_reaches_the_tool_context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from faraday_ops import budget
    from faraday_ops.workbench import runtime as runtime_mod
    from faraday_ops.workbench.events import EventBus
    from faraday_ops.workbench.model import FakeModel, ModelReply
    from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
    from faraday_ops.workbench.store import WorkbenchStore

    cfg = {
        **_cfg(),
        "data_dir": str(tmp_path / "data"),
        "seats": {
            "chat_providers": {
                "seat-model": {
                    "provider": "ollama", "model": "gemma4:12b", "private_ok": True,
                    "tools_measured": True, "context_tokens": 32768, "think": False,
                }
            },
            "seats": {"desk": {"chat": ["chat:seat-model"], "delegate": ["cli:qwen"]}},
            "presets": {"auto": ["desk"], "deep": ["desk"], "fast": ["desk"], "private": ["desk"]},
        },
    }
    seen: list[tuple[str, ...]] = []
    real = runtime_mod.ToolContext

    def recording(*args: Any, **kwargs: Any) -> ToolContext:
        ctx = real(*args, **kwargs)
        seen.append(ctx.seat_helpers)
        return ctx

    monkeypatch.setattr(runtime_mod, "ToolContext", recording)
    store = WorkbenchStore(tmp_path / "wb.db")
    runtime = AgentRuntime(
        cfg,
        store=store,
        bus=EventBus(store),
        model_factory=lambda _cfg, _agent: FakeModel([ModelReply(text="done")]),
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    started = runtime.start(RunRequest("what is this", str(workspace)))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if (runtime.store.run(started["run_id"]) or {}).get("status") in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(0.01)
    assert seen and seen[0] == ("qwen",)

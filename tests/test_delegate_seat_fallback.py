"""A position's helper list limits only the kinds of job it has a helper for.

Positions set up before the list limited anything often name only helpers that
edit files. Such a list must not refuse every review or question from that
position; read-only jobs keep Faraday's default routing, and the hand-off says so.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from faraday_ops import router, session
from faraday_ops.workbench import delegate, tools_delegate
from faraday_ops.workbench.tools import ToolContext, ToolError


def _cfg() -> dict[str, Any]:
    def provider(name: str, read_only: bool) -> dict[str, Any]:
        return {
            "name": name,
            "mode": "batch",
            "command": ["assistant", "{prompt}"],
            "read_only": read_only,
            "family": name,
            "capabilities": ["code", "text"],
        }

    providers = [provider("alpha", True), provider("qwen", True), provider("builder", False), provider("other", False)]
    return {
        "offload": {"enabled": True, "chain": [p["name"] for p in providers], "providers": providers},
        "workbench": {"delegate": {"enabled": True}},
    }


@pytest.fixture(autouse=True)
def _no_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(router, "load_routing", lambda *_a, **_k: {"order": [], "disabled": [], "roles": {}})


def test_a_writers_only_list_leaves_read_only_jobs_on_the_default() -> None:
    assert delegate.choose(_cfg(), [], None, task="review", allowed=["builder"]) == ["alpha", "qwen"]


def test_a_writers_only_list_still_limits_writing_jobs() -> None:
    assert delegate.choose(_cfg(), ["write"], None, task="implement", allowed=["builder"]) == ["builder"]
    with pytest.raises(ToolError, match=r"not a helper of this position \(Team\)"):
        delegate.choose(_cfg(), ["write"], "other", task="implement", allowed=["builder"])


def test_a_list_with_a_reader_limits_read_only_jobs() -> None:
    assert delegate.choose(_cfg(), [], None, task="review", allowed=["builder", "qwen"]) == ["qwen"]


def test_a_readers_only_list_leaves_writing_jobs_on_the_default() -> None:
    assert delegate.choose(_cfg(), ["write"], None, task="implement", allowed=["qwen"]) == ["builder", "other"]


def test_the_preview_says_the_default_was_used(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ctx = ToolContext(workspace, session.Session(perms="manual"), cfg=_cfg(), seat_helpers=("builder",))
    preview = tools_delegate._delegate_preview(ctx, {"prompt": "look at this", "task": "review"})
    assert preview.target == "ask:alpha"
    assert "This position's helper list has no helper for this job, so Faraday's default was used." in preview.diff
    assert "not a helper of this position" not in preview.diff

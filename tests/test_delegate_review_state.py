"""Tests for routing reviews to helpers with a proved review state (R4)."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import offload_review
from faraday_ops.workbench import delegate, tools_delegate
from faraday_ops.workbench.tools import ToolContext, ToolError


@pytest.fixture(autouse=True)
def _iso(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    offload_review.clear_version_cache()


def _cfg(*, include_local: bool = False) -> dict:
    providers: list[dict] = [
        {
            "name": "writer",
            "mode": "batch",
            "family": "anthropic",
            "tier": "subscription",
            "command": ["writer-cli", "-p", "{prompt}"],
            "read_only": False,
            "strengths": ["implement", "review"],
            "review": {
                "command": ["writer-cli", "-p", "{prompt}", "--plan"],
                "guard": "flags",
            },
        },
    ]
    chain = ["writer"]
    if include_local:
        providers.append(
            {
                "name": "local-ro",
                "mode": "batch",
                "family": "local",
                "tier": "local",
                "command": ["local-cli", "-p", "{prompt}"],
                "read_only": True,
                "strengths": ["review"],
            }
        )
        chain.append("local-ro")
    return {
        "offload": {
            "enabled": True,
            "chain": chain,
            "providers": providers,
        }
    }


def test_without_a_proof_a_writer_is_left_out_of_reviews(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(offload_review, "cli_version", lambda provider, **kw: "1.0.0")
    cfg = _cfg()
    with pytest.raises(ToolError, match="no proved review state"):
        delegate.choose(cfg, [], "writer", "review")


def test_with_a_proof_for_the_current_version_it_is_eligible(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(offload_review, "cli_version", lambda provider, **kw: "1.0.0")
    offload_review.save_proof("writer", version="1.0.0", ok=True)
    cfg = _cfg()
    chosen = delegate.choose(cfg, [], "writer", "review")
    assert chosen == ["writer"]


def test_with_a_proof_at_high_importance_it_comes_before_a_local_reviewer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(offload_review, "cli_version", lambda provider, **kw: "2.0.0")
    offload_review.save_proof("writer", version="2.0.0", ok=True)
    cfg = _cfg(include_local=True)
    chosen = delegate.choose(cfg, [], None, "review", importance="high")
    assert chosen[0] == "writer"


def test_a_proof_for_an_older_version_does_not_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(offload_review, "cli_version", lambda provider, **kw: "2.0.0")
    offload_review.save_proof("writer", version="1.0.0", ok=True)
    cfg = _cfg()
    with pytest.raises(ToolError, match="prove again"):
        delegate.choose(cfg, [], "writer", "review")


def test_a_writing_call_still_uses_the_normal_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(offload_review, "cli_version", lambda provider, **kw: "1.0.0")
    cfg = _cfg()
    chosen = delegate.choose(cfg, ["write"], None, "implement")
    assert chosen == ["writer"]


def test_a_private_run_is_still_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(offload_review, "cli_version", lambda provider, **kw: "1.0.0")
    offload_review.save_proof("writer", version="1.0.0", ok=True)
    cfg = _cfg()
    with pytest.raises(ToolError, match="private run"):
        delegate.choose(cfg, [], "writer", "review", private=True)


def test_preview_says_review_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(offload_review, "cli_version", lambda provider, **kw: "1.0.0")
    offload_review.save_proof("writer", version="1.0.0", ok=True)
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(workspace=ws, session="s1", cfg=_cfg())
    preview = tools_delegate._delegate_preview(
        ctx,
        {"prompt": "Check this diff", "need": [], "provider": "writer", "task": "review"},
    )
    assert preview.target == "ask:writer (review state: no edits, no shell)"
    assert "review state: no edits, no shell" in preview.diff

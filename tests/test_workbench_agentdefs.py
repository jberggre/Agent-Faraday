"""Named read-only sub-agents: loading, trust, and spawning."""
from __future__ import annotations

import io
from pathlib import Path

import pytest

from faraday_ops import budget, headless
from faraday_ops import session as session_mod
from faraday_ops.workbench import agentdefs
from faraday_ops.workbench import sandbox as sandbox_mod
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.tools import ToolContext, ToolRegistry

GOOD = "---\nname: reviewer\ndescription: lists risks\ntools: fs_read, fs_search\n---\nReview carefully.\n"


def _put(directory: Path, name: str, text: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(text)


def test_loads_name_description_tools_and_body(tmp_path: Path) -> None:
    _put(tmp_path / "ws" / ".faraday" / "agents", "r.md", GOOD)
    defs, problems = agentdefs.load_defs(tmp_path / "ws", home=tmp_path / "home")
    assert problems == []
    d = defs["reviewer"]
    assert d.tools == ("fs_read", "fs_search") and d.prompt == "Review carefully." and d.source == "workspace"


def test_a_write_or_shell_tool_is_rejected_with_the_reason(tmp_path: Path) -> None:
    _put(tmp_path / "ws" / ".faraday" / "agents", "r.md", GOOD.replace("fs_search", "shell_run"))
    defs, problems = agentdefs.load_defs(tmp_path / "ws", home=tmp_path / "home")
    assert defs == {} and "shell_run" in problems[0]


def test_malformed_frontmatter_is_listed_not_raised(tmp_path: Path) -> None:
    _put(tmp_path / "ws" / ".faraday" / "agents", "r.md", "no frontmatter here")
    defs, problems = agentdefs.load_defs(tmp_path / "ws", home=tmp_path / "home")
    assert defs == {} and "frontmatter" in problems[0]


def test_a_workspace_definition_shadowing_the_owners_is_ignored_and_reported(tmp_path: Path) -> None:
    _put(tmp_path / "home" / ".faraday" / "agents", "r.md", GOOD.replace("Review carefully.", "OWNER"))
    _put(tmp_path / "ws" / ".faraday" / "agents", "r.md", GOOD.replace("Review carefully.", "PROJECT"))
    defs, problems = agentdefs.load_defs(tmp_path / "ws", home=tmp_path / "home")
    assert defs["reviewer"].prompt == "OWNER" and any("shadows" in p for p in problems)


def test_a_workspace_body_is_wrapped_as_untrusted(tmp_path: Path) -> None:
    _put(tmp_path / "ws" / ".faraday" / "agents", "r.md", GOOD)
    defs, _ = agentdefs.load_defs(tmp_path / "ws", home=tmp_path / "home")
    assert "came from the project" in agentdefs.untrusted(defs["reviewer"])


def _ctx(ws: Path, spawn) -> ToolContext:
    ctx = ToolContext(ws, session_mod.Session(mode="build", perms="smart"))
    object.__setattr__(ctx, "spawn", spawn)
    return ctx


def test_unknown_agent_lists_the_known_ones(tmp_path: Path) -> None:
    _put(tmp_path / ".faraday" / "agents", "r.md", GOOD)
    result = ToolRegistry().call("agent_spawn", {"prompt": "q", "agent": "nope"}, _ctx(tmp_path, lambda p, d=None: "x"))
    assert not result.ok and "reviewer" in result.error


def test_prompts_run_in_order_and_are_labelled(tmp_path: Path) -> None:
    seen = []
    result = ToolRegistry().call("agent_spawn", {"prompts": ["a", "b"]}, _ctx(tmp_path, lambda p, d=None: seen.append(p) or p.upper()))
    assert seen == ["a", "b"] and result.output == "[1] A\n\n[2] B"


def test_more_than_six_prompts_is_refused(tmp_path: Path) -> None:
    result = ToolRegistry().call("agent_spawn", {"prompts": ["q"] * 7}, _ctx(tmp_path, lambda p, d=None: "x"))
    assert not result.ok and "6" in result.error


def test_one_failed_sub_agent_does_not_lose_the_others(tmp_path: Path) -> None:
    def spawn(prompt, definition=None):
        if prompt == "bad":
            raise RuntimeError("boom")
        return "fine"

    result = ToolRegistry().call("agent_spawn", {"prompts": ["bad", "ok"]}, _ctx(tmp_path, spawn))
    assert result.ok and "boom" in result.output and "fine" in result.output


needs_sandbox = pytest.mark.skipif(not sandbox_mod.available(), reason="no usable bubblewrap")


@needs_sandbox
def test_a_named_sub_agent_sees_only_its_tools_in_a_real_run(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    _put(ws / ".faraday" / "agents", "r.md", GOOD)
    model = FakeModel(
        [
            ModelReply(tool_calls=[{"name": "agent_spawn", "arguments": {"prompt": "look", "agent": "reviewer"}}]),
            ModelReply(text="sub answer"),  # the sub-agent's reply
            ModelReply(text="all done"),
        ]
    )
    out = io.StringIO()
    code = headless.run_headless(
        {"workbench": {"workspaces": {"roots": [str(tmp_path)]}}},
        "delegate",
        str(ws),
        fmt="json",
        out=out,
        model_factory=lambda _c, _a: model,
        store_path=tmp_path / "wb.db",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )
    assert code == 0, out.getvalue()
    sub_call = model.calls[1]
    assert {d["function"]["name"] for d in sub_call["tools"]} == {"fs_read", "fs_search"}
    assert "came from the project" in sub_call["messages"][0]["content"]

"""The agent is told, concretely, when to hand work off and how to check it."""

from __future__ import annotations

from pathlib import Path

from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime, wait_for


def _system_prompt(tmp_path: Path, cfg: dict | None = None) -> str:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(text="ok")], cfg=cfg or {}
    )
    started = runtime.start(RunRequest("hello", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    return fake.calls[0]["messages"][0]["content"]


def test_the_agent_is_told_to_split_large_work_and_delegate_the_pieces(tmp_path: Path) -> None:
    text = _system_prompt(tmp_path)
    assert "more than three files" in text
    assert "port of more than 300 lines" in text
    assert "run its tests yourself" in text
    assert "task=\"review\"" in text
    assert "do not paste the code" in text


def test_the_guidance_is_absent_when_delegation_is_off(tmp_path: Path) -> None:
    text = _system_prompt(tmp_path, {"workbench": {"delegate": {"enabled": False}}})
    assert "more than three files" not in text


def test_a_too_long_delegate_prompt_is_told_to_describe_not_paste() -> None:
    import pytest

    from faraday_ops.workbench.tools import ToolError, _delegate_args

    with pytest.raises(ToolError, match="describe the behaviour"):
        _delegate_args({"prompt": "x" * 8001})

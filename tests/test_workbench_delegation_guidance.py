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


def test_an_implementing_task_without_a_write_need_is_refused_with_the_fix() -> None:
    import pytest

    from faraday_ops.workbench.tools import ToolError, _delegate_args

    for task in ("implement", "mechanical"):
        with pytest.raises(ToolError, match='need=\\["write"\\]'):
            _delegate_args({"prompt": "port the file", "task": task})
    assert _delegate_args({"prompt": "port the file", "task": "implement", "need": ["write"]})[3] == "implement"


def test_a_read_only_task_needs_no_write_flag() -> None:
    from faraday_ops.workbench.tools import _delegate_args

    for task in ("review", "research", "visual"):
        assert _delegate_args({"prompt": "look at this", "task": task})[3] == task


def test_the_agent_is_told_when_to_use_quick_help_and_when_delegate(tmp_path: Path) -> None:
    text = _system_prompt(tmp_path)
    assert "`quick_help`" in text
    assert "a fact, a web search or a short snippet" in text
    assert "`delegate` for real work on files" in text

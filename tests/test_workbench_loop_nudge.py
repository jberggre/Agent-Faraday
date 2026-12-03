"""The third identical successful result is met with a plain nudge, well before the guard ends the run."""
from __future__ import annotations

from pathlib import Path

from test_workbench_runtime import make_runtime, wait_for

from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest


def _read(path: str) -> ModelReply:
    return ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": path}}])


def _tool_messages(fake, call_index: int) -> list[str]:
    return [m["content"] for m in fake.calls[call_index]["messages"] if m.get("role") == "tool"]


def test_the_third_identical_success_is_told_it_already_worked(tmp_path: Path) -> None:
    replies = [_read("a.txt") for _ in range(3)] + [ModelReply(text="done")]
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies, max_steps=30)
    (workspace / "a.txt").write_text("the same content, nothing new in here at all\n")
    started = runtime.start(RunRequest("read it", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    messages = _tool_messages(fake, 3)
    assert "already worked" not in messages[1]
    assert "already worked" in messages[2] and "do the next step" in messages[2]
    assert "change approach" not in messages[2]


def test_a_repeating_failure_still_gets_the_change_approach_warning(tmp_path: Path) -> None:
    replies = [_read("missing.txt") for _ in range(3)] + [ModelReply(text="it never existed")]
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies, max_steps=30)
    started = runtime.start(RunRequest("read it", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    messages = _tool_messages(fake, 3)
    assert "already worked" not in messages[2] and "change approach" in messages[2]


def test_eight_identical_successes_still_end_the_run(tmp_path: Path) -> None:
    replies = [_read("a.txt") for _ in range(8)] + [ModelReply(text="it kept returning the same file")]
    runtime, _fake, workspace, _store, _bus = make_runtime(tmp_path, replies, max_steps=30)
    (workspace / "a.txt").write_text("the same content, nothing new in here at all\n")
    started = runtime.start(RunRequest("read it", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"failed"})
    terminal = next(e for e in payload["events"] if e["kind"] == "run.failed")
    assert terminal["data"]["reason"].startswith("tool_loop: fs_read repeated")

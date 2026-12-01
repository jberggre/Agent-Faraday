"""A run must not end 'succeeded' while the agent's own todo list is unfinished."""

from __future__ import annotations

from pathlib import Path

from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime, wait_for


def _todos(*statuses: str) -> ModelReply:
    items = [{"content": f"step {n}", "status": s} for n, s in enumerate(statuses)]
    return ModelReply(tool_calls=[{"name": "todo_write", "arguments": {"items": items}}])


def test_a_final_answer_with_unfinished_todos_is_sent_back(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            _todos("in_progress", "pending"),
            ModelReply(text="here is a report"),
            _todos("completed", "completed"),
            ModelReply(text="really done"),
        ],
    )
    started = runtime.start(RunRequest("do it", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    done = next(e for e in payload["events"] if e["kind"] == "run.done")
    assert done["data"]["text"] == "really done"
    nudge = [m for m in fake.calls[2]["messages"] if m["role"] == "user"][-1]["content"]
    assert "step 0" in nudge and "step 1" in nudge


def test_the_nudge_is_bounded_so_a_stubborn_model_still_ends(tmp_path: Path) -> None:
    replies = [_todos("pending")] + [ModelReply(text="done anyway")] * 6
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies)
    started = runtime.start(RunRequest("do it", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    done = next(e for e in payload["events"] if e["kind"] == "run.done")
    assert done["data"]["text"] == "done anyway"
    assert len(fake.calls) <= 5


def test_a_run_without_todos_ends_at_once(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply(text="hi")])
    started = runtime.start(RunRequest("hello", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    assert len(fake.calls) == 1


def test_an_empty_reply_is_retried_instead_of_ending_the_run(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [ModelReply(), ModelReply(text="recovered")],
    )
    started = runtime.start(RunRequest("do it", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    done = next(e for e in payload["events"] if e["kind"] == "run.done")
    assert done["data"]["text"] == "recovered"
    assert "empty" in [m for m in fake.calls[1]["messages"] if m["role"] == "user"][-1]["content"]


def test_a_model_that_stays_empty_still_fails_after_the_retries(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply()] * 8)
    started = runtime.start(RunRequest("do it", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"failed"})
    terminal = next(e for e in payload["events"] if e["kind"] == "run.failed")
    assert "no text or tool call" in terminal["data"]["reason"]
    assert len(fake.calls) <= 5


def _listing() -> ModelReply:
    return ModelReply(tool_calls=[{"name": "fs_list", "arguments": {"path": "."}}])


def _last_user(fake, index: int) -> str:
    return [m for m in fake.calls[index]["messages"] if m["role"] == "user"][-1]["content"]


def test_a_stretch_of_read_only_steps_is_told_to_write_or_hand_off(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops.workbench import runtime as runtime_mod

    monkeypatch.setattr(runtime_mod, "EXPLORE_LIMIT", 3)
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, [_listing()] * 3 + [ModelReply(text="done")]
    )
    started = runtime.start(RunRequest("explore", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    nudge = _last_user(fake, 3)
    assert "3 steps" in nudge and "without writing" in nudge


def test_only_writing_or_handing_off_counts_as_progress() -> None:
    from faraday_ops.workbench.runtime import made_progress

    assert made_progress(["fs_read", "fs_write"])
    assert made_progress(["fs_patch"])
    assert made_progress(["delegate"]) and made_progress(["agent_spawn"])
    assert not made_progress(["fs_read", "fs_list", "fs_glob", "shell_run", "todo_write"])
    assert not made_progress([])


def test_the_nudge_names_delegation_only_when_the_agent_can_delegate(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops.workbench import runtime as runtime_mod

    monkeypatch.setattr(runtime_mod, "EXPLORE_LIMIT", 2)
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, [_listing()] * 2 + [ModelReply(text="done")]
    )
    started = runtime.start(RunRequest("explore", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    names = {d["function"]["name"] for d in fake.calls[2]["tools"]} if "tools" in fake.calls[2] else set()
    nudge = _last_user(fake, 2)
    assert ("delegate" in nudge) == ("delegate" in names)


def test_the_nudge_budget_resets_after_every_tool_call(tmp_path: Path) -> None:
    """A long task stalls many times; only stalls in a row should count."""
    stall = ModelReply(text="Now the next module:")
    replies: list[ModelReply] = [_todos("in_progress")]
    for _ in range(6):
        replies += [stall, _listing()]
    replies += [_todos("completed"), ModelReply(text="all finished")]
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies)
    started = runtime.start(RunRequest("long task", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded", "failed"}, timeout=8.0)
    terminal = next(e for e in payload["events"] if e["kind"] in ("run.done", "run.failed"))
    assert terminal["kind"] == "run.done", terminal["data"].get("reason")
    assert terminal["data"]["text"] == "all finished"


# -- rewriting one file again and again is not progress (campaign finding, 2026-11-29) ----------
def _approve_until_done(runtime, run_id: str) -> None:
    """File writes ask the owner; grant them the way an unattended run does inside the sandbox."""
    from faraday_ops.workbench import driver

    driver.drive(runtime, run_id, timeout_s=20, approve="sandboxed")


def _rewrite(path: str = "LOG.md") -> ModelReply:
    return ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": path, "content": "x\n"}}])


def test_rewriting_the_same_file_stops_counting_as_progress_after_a_few_times() -> None:
    from faraday_ops.workbench.runtime import REWRITE_LIMIT, made_progress

    writes: dict[str, int] = {}
    call = {"name": "fs_write", "arguments": {"path": "LOG.md", "content": "x"}}
    results = [made_progress([call], writes) for _ in range(REWRITE_LIMIT + 2)]
    assert results[:REWRITE_LIMIT] == [True] * REWRITE_LIMIT
    assert results[REWRITE_LIMIT:] == [False, False]
    other = {"name": "fs_write", "arguments": {"path": "tools/new.py", "content": "y"}}
    assert made_progress([other], writes)  # a different file is still progress


def test_a_stretch_of_rewriting_one_file_gets_the_same_nudge_as_reading(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops.workbench import runtime as runtime_mod

    monkeypatch.setattr(runtime_mod, "EXPLORE_LIMIT", 3)
    monkeypatch.setattr(runtime_mod, "REWRITE_LIMIT", 1)
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, [_rewrite() for _ in range(4)] + [ModelReply(text="done")]
    )
    started = runtime.start(RunRequest("log it", str(workspace)))
    _approve_until_done(runtime, started["run_id"])
    nudge = _last_user(fake, 4)
    assert "steps without writing anything new" in nudge
    assert "keeps failing" in nudge and "record the blocker once" in nudge


def test_writing_a_different_file_each_time_never_triggers_the_nudge(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops.workbench import runtime as runtime_mod

    monkeypatch.setattr(runtime_mod, "EXPLORE_LIMIT", 3)
    monkeypatch.setattr(runtime_mod, "REWRITE_LIMIT", 1)
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, [_rewrite(f"file{i}.txt") for i in range(5)] + [ModelReply(text="done")]
    )
    started = runtime.start(RunRequest("many files", str(workspace)))
    _approve_until_done(runtime, started["run_id"])
    assert not any("without writing" in str(m.get("content", "")) for call in fake.calls for m in call["messages"])


def test_an_empty_reply_is_told_what_is_left_to_do(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, [_todos("pending"), ModelReply(), ModelReply(text="stopped")] + [ModelReply(text="stopped")] * 4
    )
    started = runtime.start(RunRequest("do it", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    said = [m["content"] for m in fake.calls[2]["messages"] if m["role"] == "user"]
    assert any("reply was empty" in text and "step 0" in text for text in said), said

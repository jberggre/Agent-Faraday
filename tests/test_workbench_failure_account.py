"""A run that ends in failure still tells the person, in plain words, what happened."""
from __future__ import annotations

from pathlib import Path

import pytest
from test_workbench_runtime import make_runtime, wait_for

from faraday_ops import session
from faraday_ops.workbench import failure
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest


@pytest.mark.parametrize("reason,expected", [
    ("model returned no text or tool call", "The model stopped without giving an answer."),
    ("step budget spent (60)", "It used all 60 steps before finishing."),
    ("runtime budget spent (1800s)", "It ran out of time before finishing."),
    ("tool_loop: proc_read repeated the same result 8 times", "It got stuck repeating the same action."),
    ("policy_refused: shell.network", "A safety rule refused what it tried."),
    ("run refused: gpu is unmeasured", "Run refused: gpu is unmeasured."),
    ("", "It stopped without a reason being recorded."),
])
def test_reasons_are_put_in_plain_words(reason, expected):
    assert failure.friendly_reason(reason) == expected


def test_the_account_says_what_was_done_and_what_was_not():
    activity = [("fs_read", "a.py", True), ("fs_read", "b.py", True), ("fs_search", "needs_owner", True),
                ("shell_run", "pytest -q", False)]
    text = failure.account("step budget spent (60)", activity, "")
    assert text.startswith("I did not finish. It used all 60 steps before finishing.")
    assert "a.py" in text and "b.py" in text and "searched" in text and "ran 1 command" in text
    assert "wrote nothing" in text.lower()


def test_the_account_names_what_was_written():
    text = failure.account("x", [("fs_write", "campaign/STATE.md", True), ("fs_write", "tools/x.py", True)], "")
    assert "wrote campaign/STATE.md" in text and "tools/x.py" in text and "wrote nothing" not in text.lower()


def test_the_account_quotes_the_last_thing_the_model_said():
    text = failure.account("model returned no text or tool call", [], "I am unable to proceed because the seeds are missing.")
    assert "I am unable to proceed because the seeds are missing." in text
    assert "did not get as far as using any tool" in text.lower()


def test_a_long_activity_list_and_a_long_last_message_are_cut_down():
    activity = [("fs_read", f"file{i}.py", True) for i in range(40)]
    text = failure.account("x", activity, "word " * 400)
    assert len(text) < 1800 and "more" in text


def test_hostile_paths_and_controls_cannot_break_the_account():
    text = failure.account("x", [("fs_read", "a\x1b[31m\nb", True)], "ok\x00done")
    assert "\x1b" not in text and "\x00" not in text


def test_every_tool_that_writes_files_counts_as_writing():
    # A run that had edited a file with fs_multi_edit told its owner it "wrote nothing".
    from faraday_ops.workbench.tools import ToolRegistry

    specs = ToolRegistry()._specs
    names = {name for name, spec in specs.items() if spec.kind == "write"}
    counted = set(failure.WRITE_TOOLS) | set(failure.COMMIT_TOOLS)
    assert names - {"commitment_add"} <= counted
    # model_mockup asks as "network" because it can upload a render, but it also writes files.
    # Private-only tools are absent from the public build, so only registered names are compared.
    assert {n for n in counted if n in specs} - names == {"model_mockup"} & set(specs)
    for name in failure.WRITE_TOOLS:
        assert "- wrote a.py" in failure.account("x", [(name, "a.py", True)], "")
    committed = failure.account("x", [("git_commit", "a.py, b.py", True)], "")
    assert "- committed a.py, b.py" in committed and "wrote nothing" in committed


def test_it_does_not_vouch_for_what_its_commands_wrote():
    text = failure.account("x", [("shell_run", "python build.py", True)], "")
    assert "- wrote nothing itself; a command it ran may have" in text
    delegated = failure.account("x", [("delegate", "opencode", True)], "")
    assert "- wrote nothing itself; an agent it called may have" in delegated
    assert "- wrote nothing\n" in failure.account("x", [("fs_read", "a.py", True)], "")


# -- through the real runtime ---------------------------------------------------------------
def _listing(path="."):
    return ModelReply(tool_calls=[{"name": "fs_list", "arguments": {"path": path}}])


def test_an_empty_reply_failure_carries_a_plain_account_and_the_conversation_keeps_it(tmp_path: Path):
    runtime, _fake, workspace, _store, _bus = make_runtime(tmp_path, [_listing()] + [ModelReply()] * 8)
    started = runtime.start(RunRequest("look around", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"failed"})
    terminal = next(e for e in payload["events"] if e["kind"] == "run.failed")
    text = terminal["data"]["text"]
    assert "I did not finish" in text and "model stopped without giving an answer" in text.lower()
    record = session.load_session(started["session_id"])
    assert record["transcript"][-1]["role"] == "assistant" and "I did not finish" in record["transcript"][-1]["content"]


def test_what_the_model_said_before_it_stalled_is_not_lost(tmp_path: Path):
    todos = ModelReply(tool_calls=[{"name": "todo_write", "arguments": {"items": [{"content": "a", "status": "in_progress"}]}}])
    said = ModelReply(text="I am unable to proceed: the seeds do not exist yet.")
    runtime, _fake, workspace, _store, _bus = make_runtime(tmp_path, [todos, said, said, said, said] + [ModelReply()] * 8)
    started = runtime.start(RunRequest("do it", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"failed", "succeeded"})
    terminal = next(e for e in payload["events"] if e["kind"] in ("run.failed", "run.done"))
    assert "the seeds do not exist yet" in terminal["data"]["text"]


def test_a_failure_that_already_has_text_keeps_it():
    assert failure.ensure_text("the model's own words", "x", [], "") == "the model's own words"
    assert "I did not finish" in failure.ensure_text("   ", "x", [], "")


def test_the_raw_reason_is_kept_for_scripts_and_debugging():
    text = failure.account("policy_refused: shell.network", [], "")
    assert text.rstrip().endswith("(Technical reason: policy_refused: shell.network)")
    assert "(Technical reason" not in failure.account("", [], "")

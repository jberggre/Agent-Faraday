"""An answer that says it changed files, from a run that changed nothing, is asked once and then marked."""
from __future__ import annotations

from faraday_ops.workbench import claims
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime, wait_for


def _run(tmp_path, *replies):
    runtime, fake, workspace, _s, _b = make_runtime(tmp_path, list(replies))
    (workspace / "tests").mkdir()
    (workspace / "tests" / "test_a.py").write_text("def test_one(): pass\n")
    run = runtime.start(RunRequest("add two tests to tests/test_a.py", str(workspace)))
    import time

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and runtime.inspect(run["run_id"])["run"]["status"] not in ("succeeded", "failed"):
        for item in runtime.inspect(run["run_id"])["approvals"]:
            if item["status"] == "pending":
                runtime.approve(run["run_id"], item["id"], True)
        time.sleep(0.02)
    payload = wait_for(runtime, run["run_id"], {"succeeded", "failed"})
    text = [e["data"].get("text", "") for e in payload["events"] if e["kind"] in ("run.done", "run.failed")][-1]
    return text, fake


SAID = "I added both tests to `tests/test_a.py` and updated the README.md."


def test_a_run_that_changed_nothing_is_asked_once(tmp_path):
    text, fake = _run(tmp_path, ModelReply(text=SAID), ModelReply(text="Sorry: nothing was changed, the tests are not added."))
    asked = [m for m in fake.calls[-1]["messages"] if "no file was changed in this run" in str(m.get("content"))]
    assert len(asked) == 1
    assert text.startswith("Sorry: nothing was changed")


def test_saying_it_again_is_marked_for_the_owner(tmp_path):
    text, _f = _run(tmp_path, ModelReply(text=SAID), ModelReply(text=SAID))
    assert "Check: this answer says it changed files, but this run changed none" in text


def test_a_run_that_did_change_files_is_not_asked(tmp_path):
    write = ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "b.txt", "content": "x"}}])
    text, fake = _run(tmp_path, write, ModelReply(text=SAID))
    assert not any("no file was changed in this run" in str(m.get("content")) for m in fake.calls[-1]["messages"])
    assert "Check: this answer says it changed" not in text


def test_plain_answers_are_left_alone(tmp_path):
    for said in ("The tests are in tests/test_a.py; I did not change anything.", "You could add a test to tests/test_a.py."):
        assert claims.claimed_changes(said) == []
    assert claims.claimed_changes(SAID) == ["tests/test_a.py", "README.md"]


def test_a_report_of_changes_without_saying_i_counts_too():
    said = (
        "All 523 tests pass (0 failures).\n\n**Changes made in `web/workbench/app.css`:**\n"
        "1. **Line ~129**: Changed `font-weight: 700` → `font-weight: 600`.\n"
        "2. **Line ~1636**: Replaced `background: linear-gradient(...)` → `background: var(--fa-accent)`."
    )
    assert claims.claimed_changes(said) == ["web/workbench/app.css"]
    assert claims.claimed_changes("The tests in tests/test_a.py pass. Nothing needed changing.") == []

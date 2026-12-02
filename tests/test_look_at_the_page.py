"""A build run that wrote an .html page and never looked at it is asked once to call page_look."""
from __future__ import annotations

import time

from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import BUILD_RULE, LOOK_ASK, RunRequest
from test_workbench_runtime import make_runtime, wait_for


def _run(tmp_path, *replies, mode="build"):
    runtime, fake, workspace, _s, _b = make_runtime(
        tmp_path, list(replies), cfg={"workbench": {"runtime": {"look_at_pages": True}}}
    )
    run = runtime.start(RunRequest("build me a page", str(workspace), mode=mode))
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and runtime.inspect(run["run_id"])["run"]["status"] not in ("succeeded", "failed"):
        for item in runtime.inspect(run["run_id"])["approvals"]:
            if item["status"] == "pending":
                runtime.approve(run["run_id"], item["id"], True)
        time.sleep(0.02)
    wait_for(runtime, run["run_id"], {"succeeded", "failed"}, timeout=60)
    return fake


def asked(fake) -> list:
    return [m for m in fake.calls[-1]["messages"] if "have not looked at the page" in str(m.get("content"))]


def write(path):
    return ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": path, "content": "<h1>x</h1>"}}])


def test_the_build_rule_tells_the_model_to_look_once():
    assert "page_look" in BUILD_RULE and "{files}" in LOOK_ASK


def test_a_page_written_and_never_looked_at_is_asked_once(tmp_path):
    fake = _run(tmp_path, write("index.html"), ModelReply(text="Done."), ModelReply(text="Done again."))

    nudges = asked(fake)
    assert len(nudges) == 1 and "index.html" in nudges[0]["content"]


def test_a_run_that_did_look_is_not_asked(tmp_path):
    look = ModelReply(tool_calls=[{"name": "page_look", "arguments": {"path": "index.html"}}])
    fake = _run(tmp_path, write("index.html"), look, ModelReply(text="Done."))

    assert asked(fake) == []


def test_a_failed_look_still_counts_as_looking(tmp_path):
    look = ModelReply(tool_calls=[{"name": "page_look", "arguments": {"path": "missing.html"}}])
    fake = _run(tmp_path, write("index.html"), look, ModelReply(text="Done."))

    assert asked(fake) == []


def test_a_run_that_wrote_no_html_is_not_asked(tmp_path):
    fake = _run(tmp_path, write("notes.txt"), ModelReply(text="Done."))

    assert asked(fake) == []


def test_the_shipped_settings_ask_to_look_and_none_means_no_extra_step():
    from faraday_ops import config

    assert config.get(config.load(), "workbench", "runtime", "look_at_pages") is True

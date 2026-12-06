"""An approved read of a secret file must not put the secret into the run's events.

5f450d7 made such reads ask first and claimed their content is scrubbed before it is
stored, but the scrubber it built has no value to look for, so the text was stored as is.
"""

from __future__ import annotations

import json
from pathlib import Path

from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from tests.test_workbench_runtime import make_runtime, wait_for

SECRET = "plain-test-value-0000"


def _read_run(tmp_path: Path, filename: str, content: str):
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": filename}}]),
            ModelReply(text="read it"),
        ],
    )
    (workspace / filename).write_text(content, encoding="utf-8")
    started = runtime.start(RunRequest("read the file", str(workspace)))
    return runtime, fake, started["run_id"]


def test_an_approved_secret_read_keeps_the_secret_out_of_events(tmp_path: Path) -> None:
    runtime, fake, run_id = _read_run(tmp_path, ".env", f"TOKEN={SECRET}\n")
    waiting = wait_for(runtime, run_id, {"awaiting_approval"})
    approval = waiting["approvals"][0]
    assert approval["tool"] == "fs_read"
    runtime.approve(run_id, approval["id"], True)
    payload = wait_for(runtime, run_id, {"succeeded"})
    assert SECRET not in json.dumps(payload["events"])
    # The model still gets the file it was allowed to read.
    assert SECRET in json.dumps(fake.calls, default=str)


def test_an_ordinary_read_is_stored_unchanged(tmp_path: Path) -> None:
    runtime, _fake, run_id = _read_run(tmp_path, "notes.txt", "plain words\n")
    payload = wait_for(runtime, run_id, {"succeeded"})
    assert "plain words" in json.dumps(payload["events"])

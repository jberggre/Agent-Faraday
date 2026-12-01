"""One refused command is refused, and the answer still comes; a second one ends the run."""
from __future__ import annotations

import pytest

from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from tests.test_workbench_runtime import make_runtime, wait_for


def shell(script):
    return ModelReply(tool_calls=[{"name": "shell_run", "arguments": {"script": script}}])


def run(tmp_path, replies):
    runtime, fake, workspace, store, _bus = make_runtime(tmp_path, replies)
    run_id = runtime.start(RunRequest("how do I ssh in", str(workspace)))["run_id"]
    wait_for(runtime, run_id, {"succeeded", "failed"})
    row = store.connection().execute("SELECT status, reason FROM runs WHERE id=?", (run_id,)).fetchone()
    return dict(row), fake, workspace


@pytest.mark.parametrize("script", ["sudo systemctl status ssh", "systemctl restart ssh"])
def test_the_command_is_refused_and_the_answer_still_comes(tmp_path, script):
    row, fake, _ws = run(tmp_path, [shell(script), ModelReply(text="Install openssh-server first.")])
    assert row["status"] == "succeeded"
    told = str(fake.calls[1]["messages"][-1])
    assert "only drives systemctl --user" in told and "do not" in told.lower()


def test_a_second_refusal_ends_it(tmp_path):
    row, fake, _ws = run(tmp_path, [shell("systemctl status a"), shell("systemctl status b"), ModelReply(text="never")])
    assert row["status"] == "failed" and row["reason"].startswith("policy_refused") and len(fake.calls) == 2


@pytest.mark.parametrize("script", ["rm -rf /", "systemctl status a && rm -rf /", "systemctl status a; mkfs /dev/sda", "systemctl status $(rm -rf /)", "systemctl status `reboot`", "echo $(systemctl status a; rm -rf /)"])
def test_what_could_destroy_the_machine_ends_it_at_once(tmp_path, script):
    row, fake, _ws = run(tmp_path, [shell(script), ModelReply(text="never")])
    assert row["status"] == "failed" and len(fake.calls) == 1


def test_nothing_refused_is_ever_run(tmp_path, monkeypatch):
    from faraday_ops.workbench import tools

    monkeypatch.setattr(tools, "_run_argv", lambda *_a, **_k: pytest.fail("a refused command ran"))
    row, _fake, _ws = run(tmp_path, [shell("sudo systemctl status ssh"), ModelReply(text="ok")])
    assert row["status"] == "succeeded"

"""A run that keeps going until the owner's command passes, and stops when it cannot."""
from __future__ import annotations

import io
import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops import headless, paths
from faraday_ops.workbench import driver, sandbox, until
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import FakeModel, make_runtime

pytestmark = pytest.mark.skipif(not sandbox.available(), reason="no usable bwrap")


def write(path: str, content: str) -> ModelReply:
    return ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": path, "content": content}}])


def go(tmp_path, monkeypatch, replies, command="grep -q good a.txt", files=None, **extra):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, replies)
    for name, text in (files or {}).items():
        target = workspace / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    started = runtime.start(RunRequest("make it good", str(workspace), until=command, **extra))
    driver.drive(runtime, started["run_id"], timeout_s=40, approve="sandboxed")
    payload = runtime.inspect(started["run_id"])
    checks = [e["data"] for e in payload["events"] if e["kind"] == "run.check"]
    text = [e["data"]["text"] for e in payload["events"] if e["kind"] in ("run.done", "run.failed")][-1]
    return payload["run"], checks, text, fake


def test_it_passes_at_once_and_says_so(tmp_path, monkeypatch):
    run, checks, text, _f = go(tmp_path, monkeypatch, [write("a.txt", "good"), ModelReply(text="done")])
    assert run["status"] == "succeeded" and [c["ok"] for c in checks] == [True]
    assert text.startswith("done") and "`grep -q good a.txt` passed (try 1)" in text


def test_a_failure_goes_back_to_the_model_with_the_output(tmp_path, monkeypatch):
    run, checks, text, fake = go(
        tmp_path, monkeypatch,
        [write("a.txt", "bad"), ModelReply(text="I fixed it"), write("b.txt", "x"), write("c.txt", "x"),
         ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "a.txt"}}]), write("a.txt", "good"),
         ModelReply(text="now it is")],
        command="cat a.txt; grep -q good a.txt",
    )
    assert run["status"] == "succeeded" and [c["ok"] for c in checks] == [False, True]
    asked = next(m["content"] for m in fake.calls[-1]["messages"] if "failed (try 1" in str(m["content"]))
    assert "failed (try 1" in asked and "bad" in asked and "Do not change existing tests" in asked
    assert "(try 2)" in text


def test_the_models_word_is_not_enough_and_it_stops_when_nothing_changes(tmp_path, monkeypatch):
    run, checks, text, _f = go(tmp_path, monkeypatch, [ModelReply(text="all good")] * 9)
    assert run["status"] == "failed" and "the same way three times" in run["reason"]
    assert len(checks) == 3 and "all good" in text and "does not pass" in text


def test_it_is_bounded_even_when_the_output_keeps_changing(tmp_path, monkeypatch):
    run, checks, _t, _f = go(tmp_path, monkeypatch, [ModelReply(text="ok")] * 20, command="od -An -N4 -tu4 /dev/urandom; exit 1")  # BSD date has no %N
    assert run["status"] == "failed" and len(checks) == until.ROUNDS


def test_changed_tests_are_named_and_new_ones_are_not(tmp_path, monkeypatch):
    _r, _c, text, _f = go(
        tmp_path, monkeypatch,
        [ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "tests/test_a.py"}}]),
         write("tests/test_a.py", "# good\n"), write("tests/test_new.py", "x = 1\n"), ModelReply(text="done")],
        command="grep -q good tests/test_a.py", files={"tests/test_a.py": "assert 0\n", "app.py": "x = 1\n"},
    )
    assert "`tests/test_a.py`" in text and "test_new" not in text


@pytest.mark.skipif(sys.platform == "darwin", reason="reads /proc/net/dev; the macOS test below probes a socket")
def test_the_check_has_no_network_and_cannot_write_outside(tmp_path, monkeypatch):
    run, checks, _t, _f = go(
        tmp_path, monkeypatch, [ModelReply(text="x")] * 5,
        command=f"(echo x > {Path.home()}/faraday-until-probe) 2>/dev/null; tail -n +3 /proc/net/dev | cut -d: -f1; exit 1",
    )
    assert run["status"] == "failed" and checks[0]["tail"].split()[0] == "lo" and "eth" not in checks[0]["tail"]
    assert not (Path.home() / "faraday-until-probe").exists()



@pytest.mark.skipif(sys.platform != "darwin", reason="the Linux test above reads the network namespace")
def test_the_mac_check_cannot_reach_a_local_socket_or_write_outside(tmp_path, monkeypatch):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    probe = f"nc -z -G 2 127.0.0.1 {port} && echo NET-OPEN || echo NET-CLOSED"
    try:
        outside = subprocess.run(["/bin/sh", "-c", probe], capture_output=True, text=True, timeout=10)
        assert "NET-OPEN" in outside.stdout  # the probe can tell, so the sandboxed answer means something
        run, checks, _t, _f = go(
            tmp_path, monkeypatch, [ModelReply(text="x")] * 5,
            command=f"(echo x > {Path.home()}/faraday-until-probe) 2>/dev/null; {probe}; exit 1",
        )
    finally:
        listener.close()
    assert run["status"] == "failed" and "NET-CLOSED" in checks[0]["tail"] and "NET-OPEN" not in checks[0]["tail"]
    assert not (Path.home() / "faraday-until-probe").exists()

@pytest.mark.parametrize(("extra", "code"), [({"mode": "plan"}, "until_refused"), ({"until": "x" * 501}, "until_refused")])
def test_what_cannot_work_is_refused_at_the_start(tmp_path, monkeypatch, extra, code):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    runtime, _f, workspace, store, _b = make_runtime(tmp_path, [])
    with pytest.raises(WorkbenchError) as info:
        runtime.start(RunRequest("go", str(workspace), **{"until": "true", **extra}))
    assert info.value.code == code and store.list_runs() == []
    assert not runtime._workspaces and runtime._gpu_token is None


def test_without_a_sandbox_it_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    runtime, _f, workspace, _s, _b = make_runtime(
        tmp_path, [], cfg={"workbench": {"runtime": {"sandbox": "off"}}}
    )
    with pytest.raises(WorkbenchError) as info:
        runtime.start(RunRequest("go", str(workspace), until="true"))
    assert info.value.code == "until_refused" and "sandbox" in str(info.value)


def test_cancelling_during_the_check_ends_the_run_as_cancelled(tmp_path, monkeypatch):
    import threading
    import time

    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    runtime, _f, workspace, _s, _b = make_runtime(tmp_path, [ModelReply(text="done")] * 3)
    started = runtime.start(RunRequest("go", str(workspace), until="sleep 30"))
    threading.Timer(1.0, lambda: runtime.cancel(started["run_id"])).start()
    began = time.monotonic()
    while runtime.inspect(started["run_id"])["run"]["status"] == "running" and time.monotonic() - began < 15:
        time.sleep(0.05)
    assert runtime.inspect(started["run_id"])["run"]["status"] == "cancelled"


@pytest.mark.parametrize(("sent", "kept"), [("pytest -q", "pytest -q"), ("  x  ", "x"), (7, ""), (None, "")])
def test_the_request_carries_only_text(sent, kept):
    assert RunRequest.from_body({"prompt": "p", "workspace": "/w", "until": sent}).until == kept


def test_the_command_line_takes_it(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    workspace = tmp_path / "w"
    workspace.mkdir()
    cfg = {"workbench": {"workspaces": {"roots": [str(tmp_path)]}}}
    out = io.StringIO()
    from faraday_ops import budget

    code = headless.run_headless(
        cfg, "make it good", str(workspace), until="grep -q good a.txt", fmt="json", out=out, timeout_s=30,
        model_factory=lambda *_a: FakeModel([write("a.txt", "good"), ModelReply(text="done")]),
        store_path=tmp_path / "w.db", budget_path=tmp_path / "b.json",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
    )
    assert code == 0 and "passed (try 1)" in json.dumps(json.loads(out.getvalue()))


def test_durations_and_addresses_do_not_hide_a_repeat():
    assert until._steady("1 failed in 0.12s at 0xdead /tmp/x/y") == until._steady("1 failed in 3.40s at 0xbeef /tmp/q")

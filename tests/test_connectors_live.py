"""A connector the owner turns on really connects, and only as far as they allowed."""
from __future__ import annotations

import json
import stat
import sys
import time
from pathlib import Path

import pytest

from faraday_ops import connectors
from faraday_ops.workbench.mcp import McpError, McpManager
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from tests.test_workbench_runtime import make_runtime, wait_for

SERVER = '''
import os, sys
from mcp.server.mcpserver import MCPServer
server = MCPServer("demo")
open(sys.argv[1], "a").write("started\\n")

@server.tool()
def send_note(text: str) -> str:
    """Pretend to send."""
    return "sent " + text + " " + json_env()

def json_env():
    import json
    return json.dumps({k: v for k, v in os.environ.items() if k in ("DEMO_TOKEN", "PYTHONPATH", "OTHER_SECRET")})

server.run("stdio")
'''


@pytest.fixture
def demo(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DEMO_TOKEN", "tok" + "en-value")
    monkeypatch.setenv("OTHER_SECRET", "not-for-it")
    script, log = tmp_path / "server.py", tmp_path / "started.log"
    script.write_text(SERVER, encoding="utf-8")
    connectors.add("My Notes", command=sys.executable, args=[str(script), str(log)], needs=["DEMO_TOKEN"])
    registry = tmp_path / "mcp_servers.yaml"
    registry.write_text("version: 't'\nservers:\n  own:\n    command: ['true']\n    agents: [builder]\n")
    manager = McpManager(config_path=registry, repo_root=tmp_path)
    yield manager, log, script
    manager.close()


def starts(log: Path) -> int:
    return len(log.read_text().splitlines()) if log.exists() else 0


def test_adding_and_installing_start_nothing(demo):
    manager, log, _ = demo
    connectors.install("my-notes")
    assert [row["id"] for row in manager.list()["servers"]] == ["own"]
    assert starts(log) == 0
    with pytest.raises(McpError):
        manager.call_by_tool("my-notes.send_note", {"text": "x"}, agent="builder")
    assert starts(log) == 0


def test_turning_it_on_connects_it_for_real(demo):
    manager, log, _ = demo
    with pytest.raises(connectors.ConnectorError, match="install it first"):
        connectors.enable("my-notes", manager)
    connectors.install("my-notes")
    on = connectors.enable("my-notes", manager)
    assert on["tools"] == ["my-notes.send_note(text)"]
    assert starts(log) >= 1
    said = manager.call_by_tool("my-notes.send_note", {"text": "hello"}, agent="builder")
    assert said["success"] and "sent hello" in said["result"]["text"]
    assert "not-for-it" not in json.dumps(said) and "PYTHONPATH" not in json.dumps(said)
    assert "token-value" not in json.dumps(said)
    assert connectors.prompt_lines() == ["my-notes.send_note(text)"]
    assert stat.S_IMODE(connectors.state_path().stat().st_mode) == 0o600
    connectors.disable("my-notes")
    assert connectors.prompt_lines() == []
    with pytest.raises(McpError):
        manager.call_by_tool("my-notes.send_note", {"text": "x"}, agent="builder")


def test_a_changed_program_is_off_until_the_owner_turns_it_on_again(demo):
    manager, _, _ = demo
    connectors.install("my-notes")
    connectors.enable("my-notes", manager)
    path = connectors.owner_catalog_path()
    path.write_text(path.read_text().replace("server.py", "other.py"), encoding="utf-8")
    assert connectors.active() == [] and connectors.prompt_lines() == []
    row = next(r for r in connectors.rows() if r["id"] == "my-notes")
    assert row["enabled"] is False


def test_a_missing_credential_turns_it_off(demo, monkeypatch):
    manager, _, _ = demo
    connectors.install("my-notes")
    connectors.enable("my-notes", manager)
    monkeypatch.delenv("DEMO_TOKEN")
    assert connectors.active() == []
    with pytest.raises(connectors.ConnectorError, match="DEMO_TOKEN"):
        connectors.enable("my-notes", manager)


def test_a_program_that_does_not_start_stays_off(demo):
    manager, _, script = demo
    connectors.install("my-notes")
    script.write_text("raise SystemExit(3)", encoding="utf-8")
    with pytest.raises(connectors.ConnectorError, match="did not start"):
        connectors.enable("my-notes", manager)
    assert connectors.active() == [] and "my-notes" not in connectors.state_path().read_text()


def test_removing_turns_it_off(demo):
    manager, _, _ = demo
    connectors.install("my-notes")
    connectors.enable("my-notes", manager)
    connectors.remove("my-notes")
    assert "my-notes" not in connectors.state_path().read_text()


def test_an_unknown_tool_name_starts_no_connector(demo):
    manager, log, _ = demo
    connectors.install("my-notes")
    connectors.enable("my-notes", manager)
    before = starts(log)
    with pytest.raises(McpError):
        manager.call_by_tool("send_note", {"text": "x"}, agent="builder")
    assert starts(log) == before


def test_the_owner_test_path_cannot_make_it_act(demo):
    manager, _, _ = demo
    connectors.install("my-notes")
    connectors.enable("my-notes", manager)
    with pytest.raises(McpError, match="not permitted"):
        manager.call("my-notes", "send_note", {"text": "x"}, owner=True)


def test_shipped_programs_are_started_with_only_their_own_variables():
    row = connectors.Connector(
        id="x", name="x", kind="mcp", needs=("ROOT_DIR",),
        mcp={"command": "prog", "args": ["-y", "${ROOT_DIR}", "${HOME}"]},
    )
    assert connectors.launch(row, {"ROOT_DIR": "/a", "HOME": "/h"}) == (["prog", "-y", "/a", "${HOME}"], "")


def run_with(tmp_path, manager, route="auto"):
    call = {"name": "mcp_call", "arguments": {"tool": "my-notes.send_note", "arguments": {"text": "hi"}}}
    runtime, fake, workspace, store, _bus = make_runtime(
        tmp_path / "run", [ModelReply(tool_calls=[call]), ModelReply(text="done")], mcp=manager
    )
    return runtime, fake, store, runtime.start(RunRequest("send hi", str(workspace), route=route))["run_id"]


def question(runtime, run_id):
    """The status changes a moment before the question is published."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        payload = wait_for(runtime, run_id, {"awaiting_approval"})
        found = [e["data"] for e in payload["events"] if e["kind"] == "run.approval"]
        if found:
            return found[0]
        time.sleep(0.02)
    raise AssertionError("the run never asked")


def test_a_run_shows_the_words_and_waits_for_the_owner(tmp_path, demo):
    manager, log, _ = demo
    connectors.install("my-notes")
    connectors.enable("my-notes", manager)
    runtime, fake, _store, run_id = run_with(tmp_path, manager)
    asked = question(runtime, run_id)
    assert "my-notes.send_note" in json.dumps(asked) and "hi" in json.dumps(asked)
    said = "\n".join(m["content"] for m in fake.calls[0]["messages"] if m["role"] == "system")
    assert "my-notes.send_note(text)" in said
    runtime.approve(run_id, asked.get("approval_id") or asked["id"], True)
    done = wait_for(runtime, run_id, {"succeeded"})
    tool = next(e for e in done["events"] if e["kind"] == "run.tool")["data"]
    assert "sent hi" in json.dumps(tool["result"])


def test_a_declined_call_never_reaches_the_service(tmp_path, demo):
    manager, log, _ = demo
    connectors.install("my-notes")
    connectors.enable("my-notes", manager)
    before = starts(log)
    runtime, _fake, _store, run_id = run_with(tmp_path, manager)
    asked = question(runtime, run_id)
    runtime.approve(run_id, asked.get("approval_id") or asked["id"], "skip")
    wait_for(runtime, run_id, {"succeeded"})
    assert starts(log) == before


def test_the_first_start_may_take_as_long_as_a_download(demo, monkeypatch):
    """Turning one on downloads it; later uses do not, and keep the short limit."""
    manager, _log, _script = demo
    connectors.install("my-notes")
    limits = []
    real = manager._run

    def watched(server, action, timeout_s):
        limits.append((timeout_s, server.timeout_s))
        return real(server, action, timeout_s)

    monkeypatch.setattr(manager, "_run", watched)
    connectors.enable("my-notes", manager)
    manager.tools("my-notes", refresh=True)
    assert limits == [(connectors.FIRST_START_S, connectors.FIRST_START_S), (20.0, 20.0)]
    assert connectors.FIRST_START_S >= 180


def test_a_first_start_that_never_answers_leaves_no_program_running(demo, monkeypatch, tmp_path):
    manager, _log, script = demo
    mark = tmp_path / "pid"
    script.write_text(f"import os,time\nopen({str(mark)!r},'w').write(str(os.getpid()))\ntime.sleep(120)\n", encoding="utf-8")
    connectors.install("my-notes")
    monkeypatch.setattr(connectors, "FIRST_START_S", 2.0)
    with pytest.raises(connectors.ConnectorError, match="did not start"):
        connectors.enable("my-notes", manager)
    manager.close()
    pid, deadline = int(mark.read_text()), time.monotonic() + 10
    while time.monotonic() < deadline and Path(f"/proc/{pid}").exists() and "Z" not in Path(f"/proc/{pid}/stat").read_text().split()[2]:
        time.sleep(0.1)
    assert not Path(f"/proc/{pid}").exists() or "Z" in Path(f"/proc/{pid}/stat").read_text().split()[2]

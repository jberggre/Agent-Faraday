"""Defects found reviewing the ACP server: races, bad input, and blind approvals."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time

import pytest

from faraday_ops import acp
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.model import ModelReply
from tests.test_acp import Client, build

SHELL = {"name": "shell_run", "arguments": {"command": "echo hi", "network": True}}
WRITE = {"name": "fs_write", "arguments": {"path": "a.txt", "content": "new line here\n"}}


def opened(tmp_path, responses, **kw):
    cfg, runtime, _fake, workspace = build(tmp_path, responses, **kw)
    client = Client(cfg, runtime)
    sid = client.wait_response(client.request("session/new", {"cwd": str(workspace), "mcpServers": []}))[
        "result"
    ]["sessionId"]
    return client, sid


def prompt(client, sid, text="go"):
    return client.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]})


def test_the_next_prompt_is_accepted_as_soon_as_the_last_one_answered(tmp_path):
    client, sid = opened(tmp_path, [ModelReply(text=f"answer {n}") for n in range(15)])
    for n in range(15):
        reply = client.wait_response(prompt(client, sid, f"turn {n}"))
        assert reply.get("result") == {"stopReason": "end_turn"}, reply


def test_the_session_is_free_before_the_answer_is_sent(tmp_path):
    """Otherwise a client that prompts again at once is told a run is still active."""
    cfg, runtime, _fake, workspace = build(tmp_path, [ModelReply(text="a")])
    server = acp._Server(cfg, stdin=io.StringIO(), stdout=io.StringIO(), runtime=runtime)
    session = acp._Session("s", str(workspace), busy=True)
    seen = []
    server._respond = lambda _id, _result: seen.append(session.busy)
    server._prompt_worker(session, 1, "go")
    assert seen == [False]


def test_a_workspace_still_being_released_is_waited_for(tmp_path):
    cfg, runtime, _fake, workspace = build(tmp_path, [ModelReply(text="a")])
    server = acp._Server(cfg, stdin=io.StringIO(), stdout=io.StringIO(), runtime=runtime)
    real, tries = runtime.start, []

    def start(request):
        tries.append(1)
        if len(tries) < 3:
            raise WorkbenchError(409, "workspace_busy", "a run already owns this workspace")
        return real(request)

    runtime.start = start
    out = []
    server._respond = lambda _id, result: out.append(result)
    server._prompt_worker(acp._Session("s", str(workspace), busy=True, faraday_session_id=""), 1, "go")
    assert out == [{"stopReason": "end_turn"}]


@pytest.mark.parametrize("cwd", ["/a\u0000b", "/" + "x" * 5000, 7, None, ["/tmp"]])
def test_an_odd_folder_is_an_error_and_the_server_lives(tmp_path, cwd):
    client, _sid = opened(tmp_path, [])
    assert client.wait_response(client.request("session/new", {"cwd": cwd}))["error"]["code"] == -32602
    assert "result" in client.wait_response(client.request("initialize", {"protocolVersion": 1}))


def test_absurd_nesting_does_not_end_the_server(tmp_path):
    client, _sid = opened(tmp_path, [])
    client.send_raw("[" * 200_000 + "\n")
    assert "result" in client.wait_response(client.request("initialize", {"protocolVersion": 1}))


def test_a_message_that_is_not_an_object_is_an_invalid_request(tmp_path):
    client, _sid = opened(tmp_path, [])
    client.send_raw("[1]\n")
    assert client.wait_response(None)["error"]["code"] == -32600


def asked_text(client):
    request = client.requests.get(timeout=5)
    return request, request["params"]["toolCall"]["content"][0]["content"]["text"]


def test_the_editor_sees_the_change_it_is_asked_to_allow(tmp_path):
    client, sid = opened(tmp_path, [ModelReply(tool_calls=[WRITE]), ModelReply(text="ok")])
    done = prompt(client, sid)
    request, text = asked_text(client)
    assert "a.txt" in text and "+new line here" in text
    client.reply(request["id"], {"outcome": {"outcome": "cancelled"}})
    client.wait_response(done)


def test_the_editor_is_told_about_network_use_and_a_missing_sandbox():
    server = acp._Server.__new__(acp._Server)
    params = server._permission_params(
        acp._Session("s", "/w"),
        {
            "id": "a", "kind": "shell", "tool": "shell_run", "target": "curl x", "command": ["curl", "x"],
            "network": True, "sandbox": "off", "reason": "would run this",
        },
    )
    text = params["toolCall"]["content"][0]["content"]["text"]
    assert "curl x" in text and "network" in text and "no sandbox" in text


def test_a_true_id_is_not_the_number_one(tmp_path):
    client, sid = opened(tmp_path, [ModelReply(tool_calls=[WRITE]), ModelReply(text="ok")])
    done = prompt(client, sid)
    request = client.requests.get(timeout=5)
    assert request["id"] == 1
    client.reply(True, {"outcome": {"outcome": "selected", "optionId": "allow"}})
    time.sleep(0.4)
    assert not (tmp_path / "workspace" / "a.txt").exists()
    client.reply(request["id"], {"outcome": {"outcome": "selected", "optionId": "reject"}})
    client.wait_response(done)
    assert not (tmp_path / "workspace" / "a.txt").exists()


def test_the_command_keeps_stdout_for_the_protocol(tmp_path):
    code = (
        "import sys; from faraday_ops import acp, cli\n"
        "real = acp.serve\n"
        "def noisy(cfg, **kw):\n    print('library chatter'); return real(cfg, **kw)\n"
        "acp.serve = noisy\n"
        "sys.exit(cli.main(['acp']))\n"
    )
    env = {**os.environ, "FARADAY_HOME": str(tmp_path / "home"), "FARADAY_DATA_DIR": str(tmp_path / "data")}
    asked = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}).encode()
    out = subprocess.run(
        [sys.executable, "-c", code], input=b"\xff\xfe\n" + asked + b"\n", capture_output=True, env=env, timeout=60
    )
    lines = [json.loads(line) for line in out.stdout.decode().splitlines()]
    assert any(line.get("id") == 1 and "result" in line for line in lines), out.stderr
    assert b"library chatter" in out.stderr


def test_a_client_that_went_away_does_not_raise(tmp_path):
    cfg, runtime, _fake, _ws = build(tmp_path, [])
    gone = io.StringIO()
    gone.close()
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}) + "\n"
    assert acp.serve(cfg, stdin=io.StringIO(line), stdout=gone, runtime=runtime) == 0


def test_a_choice_that_is_refused_does_not_leave_the_run_waiting(tmp_path):
    ask = {"name": "ask_owner", "arguments": {"question": "Which?", "choices": ["my diagnosis", "other"]}}
    cfg, runtime, _fake, workspace = build(tmp_path, [ModelReply(tool_calls=[ask]), ModelReply(text="went on")])
    runtime.cfg = {**runtime.cfg, "seats": {"private_keywords": ["diagnosis"]}}
    client = Client(cfg, runtime)
    sid = client.wait_response(client.request("session/new", {"cwd": str(workspace)}))["result"]["sessionId"]
    done = prompt(client, sid)
    request = client.requests.get(timeout=5)
    client.reply(request["id"], {"outcome": {"outcome": "selected", "optionId": "choice-0"}})
    assert client.wait_response(done, timeout=6)["result"]["stopReason"] == "end_turn"

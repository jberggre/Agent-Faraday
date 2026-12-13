"""Faraday as an ACP client: one prompt to a fake outside agent over real pipes."""
from __future__ import annotations

import json
import os
import sys
import threading
import time

import pytest

from faraday_ops import acp_client, cli
from faraday_ops.acp_client import AcpError

FAKE = r'''
import json
import os
import subprocess
import sys
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "basic"
marker = sys.argv[2] if len(sys.argv) > 2 else ""


def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def chunk(text):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {
        "sessionId": "s1",
        "update": {"sessionUpdate": "agent_message_chunk",
                   "content": {"type": "text", "text": text}}}})


def thought(text):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {
        "sessionId": "s1",
        "update": {"sessionUpdate": "agent_thought_chunk",
                   "content": {"type": "text", "text": text}}}})


def tool(title):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {
        "sessionId": "s1",
        "update": {"sessionUpdate": "tool_call", "toolCallId": "t", "title": title}}})


def request(rid, method, params):
    send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    while True:
        line = sys.stdin.readline()
        if not line:
            return None
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if message.get("id") == rid:
            return message


for line in sys.stdin:
    try:
        message = json.loads(line)
    except ValueError:
        continue
    method = message.get("method")
    rid = message.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid,
              "result": {"protocolVersion": 1, "agentInfo": {"name": "fake"}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "s1"}})
    elif method == "session/load":
        requested = (message.get("params") or {}).get("sessionId")
        if requested == "missing":
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32001, "message": "unknown session"}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": requested}})
    elif method == "session/prompt":
        if mode == "basic":
            chunk("Hello ")
            thought("SECRET THOUGHT")
            tool("read: a.txt")
            chunk("world")
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        elif mode == "refusal":
            chunk("nope")
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "refusal"}})
        elif mode == "noise":
            sys.stdout.write("not json\n\n[1, 2]\n{\"broken\": \n")
            sys.stdout.flush()
            chunk("ok")
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        elif mode == "permission":
            only_allow = request(900, "session/request_permission", {
                "sessionId": "s1",
                "toolCall": {"toolCallId": "t1", "title": "Run shell"},
                "options": [
                    {"optionId": "yes", "name": "Allow", "kind": "allow_once"},
                ]})
            chunk("FIRST:" + json.dumps(only_allow))
            with_reject = request(901, "session/request_permission", {
                "sessionId": "s1",
                "toolCall": {"toolCallId": "t2", "title": "Delete file"},
                "options": [
                    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "no", "name": "No", "kind": "reject_once"},
                ]})
            chunk("SECOND:" + json.dumps(with_reject))
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        elif mode == "request":
            answer = request(900, "fs/read_text_file", {"path": "/etc/passwd"})
            chunk("ANSWER:" + json.dumps(answer))
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        elif mode == "env":
            chunk("KEYS:" + json.dumps({
                "acme": os.environ.get("ACME_SECRET_KEY"),
                "github": os.environ.get("GITHUB_TOKEN"),
                "path": bool(os.environ.get("PATH")),
            }))
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        elif mode == "exit":
            sys.stderr.write("boom from fake\n")
            sys.stderr.flush()
            raise SystemExit(3)
        elif mode == "huge":
            sys.stdout.write("x" * 2000001 + "\n")
            sys.stdout.flush()
            time.sleep(5)
        elif mode == "grandchild":
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            if marker:
                with open(marker, "w") as handle:
                    handle.write(str(child.pid))
            time.sleep(60)
        elif mode == "hang":
            if marker:
                with open(marker, "w") as handle:
                    handle.write("ready")
            time.sleep(60)
'''


def _argv(tmp_path, mode: str, extra: str | None = None) -> list[str]:
    script = tmp_path / "fake_agent.py"
    if not script.exists():
        script.write_text(FAKE, encoding="utf-8")
    argv = [sys.executable, str(script), mode]
    if extra is not None:
        argv.append(extra)
    return argv


def _wait_for_file(path, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.02)
    return False


def _wait_dead(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        time.sleep(0.05)
    return False


def test_reply_text_is_joined_and_thoughts_are_excluded(tmp_path):
    seen: list[str] = []
    reply = acp_client.ask(
        _argv(tmp_path, "basic"), "hello", tmp_path, on_text=seen.append
    )
    assert reply.text == "Hello world"
    assert "SECRET THOUGHT" not in reply.text
    assert seen == ["Hello ", "world"]
    assert reply.stop_reason == "end_turn"
    assert reply.agent == "fake"
    assert reply.tools == ("read: a.txt",)
    assert reply.refused == ()
    assert reply.session_id == "s1"


def test_session_load_resumes_or_errors_cleanly(tmp_path):
    resumed = acp_client.ask(_argv(tmp_path, "basic"), "continue", tmp_path, session_id="prev-42")
    assert resumed.text == "Hello world"
    assert resumed.session_id == "prev-42"

    with pytest.raises(AcpError, match="unknown session"):
        acp_client.ask(_argv(tmp_path, "basic"), "continue", tmp_path, session_id="missing")


def test_on_permission_callback_allows_valid_choice_and_fails_closed_otherwise(tmp_path):
    # Valid callback choice approves the offered optionId without marking title refused.
    reply_allow = acp_client.ask(
        _argv(tmp_path, "permission"),
        "go",
        tmp_path,
        on_permission=lambda params: params["options"][0]["optionId"],
    )
    first = json.loads(reply_allow.text.split("FIRST:", 1)[1].split("SECOND:", 1)[0])
    second = json.loads(reply_allow.text.split("SECOND:", 1)[1])
    assert first["result"]["outcome"] == {"outcome": "selected", "optionId": "yes"}
    assert second["result"]["outcome"] == {"outcome": "selected", "optionId": "allow"}
    assert reply_allow.refused == ()

    # Unknown optionId or exception fails closed back to reject/cancelled.
    reply_bad = acp_client.ask(
        _argv(tmp_path, "permission"),
        "go",
        tmp_path,
        on_permission=lambda _params: "forged-option",
    )
    first_bad = json.loads(reply_bad.text.split("FIRST:", 1)[1].split("SECOND:", 1)[0])
    second_bad = json.loads(reply_bad.text.split("SECOND:", 1)[1])
    assert first_bad["result"]["outcome"] == {"outcome": "cancelled"}
    assert second_bad["result"]["outcome"] == {"outcome": "selected", "optionId": "no"}
    assert reply_bad.refused == ("Run shell", "Delete file")

    def boom(_params):
        raise RuntimeError("bridge down")

    reply_err = acp_client.ask(_argv(tmp_path, "permission"), "go", tmp_path, on_permission=boom)
    assert reply_err.refused == ("Run shell", "Delete file")


def test_permission_is_refused_even_when_only_allow_is_offered(tmp_path):
    reply = acp_client.ask(_argv(tmp_path, "permission"), "go", tmp_path)
    first = json.loads(reply.text.split("FIRST:", 1)[1].split("SECOND:", 1)[0])
    second = json.loads(reply.text.split("SECOND:", 1)[1])
    assert first["result"]["outcome"] == {"outcome": "cancelled"}
    assert second["result"]["outcome"] == {"outcome": "selected", "optionId": "no"}
    assert reply.refused == ("Run shell", "Delete file")


def test_any_other_agent_request_gets_method_not_found(tmp_path):
    reply = acp_client.ask(_argv(tmp_path, "request"), "go", tmp_path)
    answer = json.loads(reply.text.split("ANSWER:", 1)[1])
    assert answer["error"]["code"] == -32601


def test_non_json_noise_is_ignored(tmp_path):
    reply = acp_client.ask(_argv(tmp_path, "noise"), "go", tmp_path)
    assert reply.text == "ok"
    assert reply.stop_reason == "end_turn"


def test_timeout_kills_the_grandchild_too(tmp_path):
    marker = tmp_path / "grandchild.pid"
    with pytest.raises(AcpError, match="timed out"):
        acp_client.ask(
            _argv(tmp_path, "grandchild", str(marker)), "go", tmp_path, timeout_s=2.0
        )
    assert marker.exists()
    assert _wait_dead(int(marker.read_text()))


def test_cancel_stops_the_child(tmp_path):
    marker = tmp_path / "ready"
    cancel = threading.Event()
    failures: list[BaseException] = []

    def run() -> None:
        try:
            acp_client.ask(
                _argv(tmp_path, "hang", str(marker)),
                "go",
                tmp_path,
                timeout_s=30.0,
                cancel=cancel,
            )
        except BaseException as exc:  # noqa: BLE001 - the test inspects what escaped
            failures.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    assert _wait_for_file(marker)
    cancel.set()
    worker.join(timeout=10.0)
    assert not worker.is_alive()
    assert len(failures) == 1
    assert isinstance(failures[0], AcpError)
    assert "cancel" in str(failures[0]).lower()


def test_early_exit_reports_the_childs_stderr(tmp_path):
    with pytest.raises(AcpError) as info:
        acp_client.ask(_argv(tmp_path, "exit"), "go", tmp_path)
    assert "boom from fake" in str(info.value)


def test_a_line_over_the_limit_is_an_error(tmp_path):
    with pytest.raises(AcpError, match="2000000"):
        acp_client.ask(_argv(tmp_path, "huge"), "go", tmp_path, timeout_s=20.0)


def test_freebuff_is_refused_by_name_and_by_path(tmp_path):
    with pytest.raises(AcpError, match="freebuff"):
        acp_client.ask(["freebuff", "--acp"], "go", tmp_path)
    with pytest.raises(AcpError, match="freebuff"):
        acp_client.ask([str(tmp_path / "bin" / "freebuff"), "acp"], "go", tmp_path)


def test_secrets_in_the_parent_environment_do_not_reach_the_child(tmp_path, monkeypatch):
    monkeypatch.setenv("ACME_SECRET_KEY", "sk_live_never")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_never")
    reply = acp_client.ask(_argv(tmp_path, "env"), "go", tmp_path)
    payload = json.loads(reply.text.split("KEYS:", 1)[1])
    assert payload["acme"] is None
    assert payload["github"] is None
    assert payload["path"] is True


def _run_cli(monkeypatch, argv: list[str]) -> int:
    monkeypatch.setattr(cli.config_mod, "load", lambda *a, **k: {})
    return cli.main(argv)


def test_cli_unknown_agent_exits_two(tmp_path, monkeypatch, capsys):
    code = _run_cli(
        monkeypatch, ["acp", "--ask", "not-an-agent", "--cwd", str(tmp_path), "hi"]
    )
    assert code == 2
    assert "unknown agent" in capsys.readouterr().err


def test_cli_prints_the_reply_and_exits_zero(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(acp_client.AGENTS, "fake", tuple(_argv(tmp_path, "basic")))
    code = _run_cli(monkeypatch, ["acp", "--ask", "fake", "--cwd", str(tmp_path), "hi"])
    assert code == 0
    assert capsys.readouterr().out.strip() == "Hello world"


def test_cli_json_prints_the_whole_reply(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(acp_client.AGENTS, "fake", tuple(_argv(tmp_path, "basic")))
    code = _run_cli(
        monkeypatch, ["acp", "--ask", "fake", "--json", "--cwd", str(tmp_path), "hi"]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["text"] == "Hello world"
    assert payload["stop_reason"] == "end_turn"
    assert payload["agent"] == "fake"


def test_cli_non_end_turn_and_acp_error_exit_one(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(acp_client.AGENTS, "fake", tuple(_argv(tmp_path, "refusal")))
    assert (
        _run_cli(monkeypatch, ["acp", "--ask", "fake", "--cwd", str(tmp_path), "hi"])
        == 1
    )
    assert capsys.readouterr().out.strip() == "nope"
    monkeypatch.setitem(acp_client.AGENTS, "fake", tuple(_argv(tmp_path, "exit")))
    assert (
        _run_cli(monkeypatch, ["acp", "--ask", "fake", "--cwd", str(tmp_path), "hi"])
        == 1
    )
    assert "boom from fake" in capsys.readouterr().err

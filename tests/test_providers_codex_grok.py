"""Tests for CodexAppServerAdapter and opt-in stateless GrokModelProvider."""
from __future__ import annotations

import io
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from faraday_ops.providers_codex_grok import (
    CodexAdapterError,
    CodexAppServerAdapter,
    GrokModelProvider,
    GrokProviderError,
    GrokReply,
)
from faraday_ops.providers_conformance import REDACTED, AdapterProtocol, run_conformance_suite

DEMO_KEY = "".join(["xai", "-", "demo", "_", "0123456789abcdef012345"])
DEMO_SECRET = "".join(["sk", "-", "codex", "-", "0123456789abcdef012345"])

FAKE_CODEX = r'''
import json
import os
import subprocess
import sys
import time

scenario = os.environ.get("FAKE_CODEX_SCENARIO", "basic")
methods_log = os.environ.get("FAKE_CODEX_METHODS_LOG")
recorded = []

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

def notify(method, params):
    send({"jsonrpc": "2.0", "method": method, "params": params})

def req_client(rid, method, params):
    send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    while True:
        line = sys.stdin.readline()
        if not line:
            return None
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("id") == rid:
            return msg

thread_id = "thr-1"
for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    method = msg.get("method")
    rid = msg.get("id")
    if method:
        recorded.append(method)
        if methods_log:
            with open(methods_log, "w", encoding="utf-8") as fh:
                json.dump(recorded, fh)

    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {"userAgent": "codex-fake/1.0"}})
    elif method == "initialized":
        continue
    elif method == "thread/start":
        send({"jsonrpc": "2.0", "id": rid, "result": {"thread": {"id": thread_id}}})
    elif method == "thread/resume":
        requested = (msg.get("params") or {}).get("threadId")
        if requested == "missing-session":
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32001, "message": "thread not found"}})
        else:
            thread_id = requested
            send({"jsonrpc": "2.0", "id": rid, "result": {"thread": {"id": thread_id}}})
    elif method == "turn/interrupt":
        if os.environ.get("FAKE_CODEX_INTERRUPT_MARKER"):
            with open(os.environ["FAKE_CODEX_INTERRUPT_MARKER"], "w", encoding="utf-8") as fh:
                fh.write("interrupted")
        notify("turn/completed", {"turn": {"id": "turn-1", "status": "interrupted"}})
        raise SystemExit(0)
    elif method == "turn/start":
        send({"jsonrpc": "2.0", "id": rid, "result": {"turn": {"id": "turn-1", "status": "inProgress"}}})
        if scenario == "crash":
            sys.stderr.write("codex app-server crashed\n")
            sys.stderr.flush()
            raise SystemExit(3)
        elif scenario == "cancel":
            marker = os.environ.get("FAKE_CODEX_GRANDCHILD_MARKER")
            if marker:
                child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                with open(marker, "w", encoding="utf-8") as fh:
                    fh.write(str(child.pid))
            # Wait to receive turn/interrupt on stdin
            for extra in sys.stdin:
                try:
                    m2 = json.loads(extra)
                except ValueError:
                    continue
                if m2.get("method") == "turn/interrupt":
                    if os.environ.get("FAKE_CODEX_INTERRUPT_MARKER"):
                        with open(os.environ["FAKE_CODEX_INTERRUPT_MARKER"], "w", encoding="utf-8") as fh:
                            fh.write("interrupted")
                    break
            time.sleep(60)
        elif scenario == "timeout":
            time.sleep(60)
        elif scenario == "malformed":
            sys.stdout.write("non-json noise\n{\"broken\":\n")
            sys.stdout.flush()
            notify("item/agentMessage/delta", {"delta": "clean"})
            notify("turn/completed", {"turn": {"id": "turn-1", "status": "completed"}})
        elif scenario == "approval":
            ans = req_client(901, "item/commandExecution/requestApproval", {
                "threadId": thread_id,
                "turnId": "turn-1",
                "itemId": "cmd-1",
                "command": "pytest -q",
                "reason": "run tests",
            })
            decision = ((ans or {}).get("result") or {}).get("decision")
            notify("item/agentMessage/delta", {"delta": f"approval:{decision}"})
            notify("turn/completed", {"turn": {"id": "turn-1", "status": "completed"}})
        elif scenario == "usage":
            notify("item/agentMessage/delta", {"delta": "used"})
            notify("thread/tokenUsage/updated", {"tokenUsage": {"total": {"inputTokens": 30, "outputTokens": 12, "cachedInputTokens": 5}}})
            notify("turn/completed", {"turn": {"id": "turn-1", "status": "completed"}})
        elif scenario == "redaction":
            secret = os.environ.get("FAKE_CODEX_SECRET", "")
            notify("item/agentMessage/delta", {"delta": f"secret={secret}"})
            notify("turn/completed", {"turn": {"id": "turn-1", "status": "completed"}})
        else:
            notify("item/started", {"item": {"id": "tool-1", "type": "commandExecution", "command": "ls"}})
            notify("item/agentMessage/delta", {"delta": "Hello "})
            notify("item/agentMessage/delta", {"delta": "Codex"})
            notify("item/completed", {"item": {"id": "msg-1", "type": "agentMessage", "text": "Hello Codex"}})
            notify("thread/tokenUsage/updated", {"tokenUsage": {"last": {"inputTokens": 8, "outputTokens": 4}}})
            notify("turn/completed", {"turn": {"id": "turn-1", "status": "completed"}})
'''


def _fake_codex_cmd(tmp_path: Path) -> list[str]:
    script = tmp_path / "fake_codex.py"
    if not script.exists():
        script.write_text(FAKE_CODEX, encoding="utf-8")
    return [sys.executable, str(script)]


def _wait_for_file(path: Path, timeout: float = 5.0) -> bool:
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


def test_codex_adapter_passes_conformance_suite(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("CODEX_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("CHATGPT_ACCESS_TOKEN", raising=False)

    cmd = _fake_codex_cmd(tmp_path)
    auth_file = tmp_path / "auth.json"
    auth_file.write_text(json.dumps({"access_token": DEMO_SECRET}), encoding="utf-8")

    def make_adapter(scenario: str) -> CodexAppServerAdapter:
        if scenario == "unauthenticated":
            return CodexAppServerAdapter(command=cmd, auth_file=tmp_path / "missing_auth.json")
        return CodexAppServerAdapter(
            command=cmd,
            auth_file=auth_file,
            env={
                "FAKE_CODEX_SCENARIO": scenario,
                "FAKE_CODEX_SECRET": DEMO_SECRET,
            },
        )

    assert isinstance(make_adapter("basic"), AdapterProtocol)
    report = run_conformance_suite(make_adapter, cwd=tmp_path, secret_marker=DEMO_SECRET)
    assert report.passed is True
    assert report.provider == "codex_app_server"


def test_codex_rejects_removed_mcp_server_and_freebuff(tmp_path):
    with pytest.raises(CodexAdapterError, match="removed Codex MCP server path"):
        CodexAppServerAdapter(command=["codex", "mcp-server"])

    with pytest.raises(CodexAdapterError, match="removed Codex MCP server path"):
        CodexAppServerAdapter(command=["codex", "mcp"])

    with pytest.raises(CodexAdapterError, match="freebuff"):
        CodexAppServerAdapter(command=["freebuff", "app-server"])


def test_codex_jsonrpc_lifecycle_and_cancel_interrupt(tmp_path):
    methods_log = tmp_path / "methods.json"
    adapter = CodexAppServerAdapter(
        command=_fake_codex_cmd(tmp_path),
        env={"FAKE_CODEX_METHODS_LOG": str(methods_log)},
    )
    res = adapter.start_and_run("hello", tmp_path)
    assert res.ok is True
    assert res.text == "Hello Codex"
    assert res.tools == ("ls",)
    assert json.loads(methods_log.read_text(encoding="utf-8")) == [
        "initialize",
        "initialized",
        "thread/start",
        "turn/start",
    ]

    # Cancel sends turn/interrupt and stops grandchild processes
    marker = tmp_path / "grandchild.pid"
    interrupt_marker = tmp_path / "interrupt.txt"
    cancel = threading.Event()
    cancel_adapter = CodexAppServerAdapter(
        command=_fake_codex_cmd(tmp_path),
        env={
            "FAKE_CODEX_SCENARIO": "cancel",
            "FAKE_CODEX_GRANDCHILD_MARKER": str(marker),
            "FAKE_CODEX_INTERRUPT_MARKER": str(interrupt_marker),
        },
    )

    results: list = []

    def _run() -> None:
        results.append(
            cancel_adapter.start_and_run("hang", tmp_path, timeout_s=15.0, cancel=cancel)
        )

    worker = threading.Thread(target=_run)
    worker.start()
    assert _wait_for_file(marker)
    cancel.set()
    worker.join(timeout=10.0)
    assert not worker.is_alive()
    c_res = results[0]
    assert c_res.ok is False
    assert c_res.cancelled is True
    assert _wait_for_file(interrupt_marker)
    assert _wait_dead(int(marker.read_text(encoding="utf-8")))


def test_codex_approval_digest_verification(tmp_path):
    adapter = CodexAppServerAdapter(
        command=_fake_codex_cmd(tmp_path),
        env={"FAKE_CODEX_SCENARIO": "approval"},
    )
    bad = adapter.start_and_run(
        "run",
        tmp_path,
        approval_fn=lambda _req: {"allowed": True, "action_digest": "f" * 64},
    )
    assert bad.refused == ("commandExecution",)
    assert bad.text == "approval:decline"

    good = adapter.start_and_run(
        "run",
        tmp_path,
        approval_fn=lambda req: {"allowed": True, "action_digest": req["action_digest"]},
    )
    assert good.refused == ()
    assert good.text == "approval:accept"


def test_grok_disabled_by_default_and_refuses_calls(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    grok = GrokModelProvider()
    assert grok.enabled is False
    manifest = grok.probe()
    assert manifest.provider == "xai_grok"
    assert manifest.extra["enabled"] is False
    assert manifest.extra["stateless"] is True
    assert manifest.extra["local_tool_execution"] is False
    assert grok.auth_status().authenticated is False

    with pytest.raises(GrokProviderError, match="disabled"):
        grok.chat([{"role": "user", "content": "hi"}])


def test_grok_stateless_chat_and_tool_calls_with_injectable_transport(tmp_path):
    captured: list[dict] = []

    def fake_transport(request: urllib.request.Request, timeout: float) -> bytes:
        body = json.loads(request.data.decode("utf-8"))
        captured.append(
            {
                "url": request.full_url,
                "auth": request.get_header("Authorization"),
                "timeout": timeout,
                "body": body,
            }
        )
        return json.dumps(
            {
                "model": "grok-3",
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "Checking status.",
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {
                                        "name": "list_files",
                                        "arguments": json.dumps({"path": str(tmp_path)}),
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 15, "completion_tokens": 7, "total_tokens": 22},
            }
        ).encode("utf-8")

    grok = GrokModelProvider(enabled=True, api_key=DEMO_KEY, transport=fake_transport)
    assert grok.auth_status().authenticated is True

    deltas: list[str] = []
    tools = [
        {
            "type": "function",
            "function": {
                "name": "list_files",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
        }
    ]
    reply = grok.chat(
        [{"role": "user", "content": "list workspace"}],
        tools=tools,
        on_delta=deltas.append,
    )
    assert isinstance(reply, GrokReply)
    assert reply.text == "Checking status."
    assert deltas == ["Checking status."]
    assert reply.finish_reason == "tool_calls"
    assert reply.usage == {"prompt": 15, "completion": 7, "total": 22}
    assert reply.tool_calls == [
        {
            "id": "call-1",
            "type": "function",
            "name": "list_files",
            "arguments": {"path": str(tmp_path)},
        }
    ]

    # Second call must remain stateless (does not accumulate previous messages)
    grok.chat([{"role": "user", "content": "second prompt"}])
    assert len(captured) == 2
    assert captured[0]["url"] == "https://api.x.ai/v1/chat/completions"
    assert captured[0]["auth"] == f"Bearer {DEMO_KEY}"
    assert len(captured[1]["body"]["messages"]) == 1
    assert captured[1]["body"]["messages"][0]["content"] == "second prompt"


def test_grok_injectable_opener_and_error_redaction():
    class _FakeResponse:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self) -> bytes:
            return self._payload

    class _FakeOpener:
        def open(self, request: urllib.request.Request, timeout: float = 0.0):
            del request, timeout
            return _FakeResponse(
                json.dumps(
                    {
                        "model": "grok-3",
                        "choices": [{"finish_reason": "stop", "message": {"content": "via opener"}}],
                        "usage": {"prompt_tokens": 3, "completion_tokens": 2},
                    }
                ).encode("utf-8")
            )

    grok = GrokModelProvider(enabled=True, api_key=DEMO_KEY, opener=_FakeOpener())
    reply = grok.chat([{"role": "user", "content": "ping"}])
    assert reply.text == "via opener"
    assert reply.usage == {"prompt": 3, "completion": 2, "total": 5}

    # HTTP error redacts any leaked key
    def fail_transport(request: urllib.request.Request, timeout: float):
        del timeout
        raise urllib.error.HTTPError(
            request.full_url,
            401,
            "Unauthorized",
            {},
            io.BytesIO(f"bad key {DEMO_KEY}".encode("utf-8")),
        )

    failing = GrokModelProvider(enabled=True, api_key=DEMO_KEY, transport=fail_transport)
    with pytest.raises(GrokProviderError) as exc_info:
        failing.chat([{"role": "user", "content": "ping"}])
    assert DEMO_KEY not in str(exc_info.value)
    assert REDACTED in str(exc_info.value)

    # Missing key fails cleanly
    missing = GrokModelProvider(enabled=True, api_key_env="MISSING_XAI_KEY_FOR_TEST")
    with pytest.raises(GrokProviderError, match="API key is missing"):
        missing.chat([{"role": "user", "content": "ping"}])

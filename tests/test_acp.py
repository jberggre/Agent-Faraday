"""The Agent Client Protocol stdio server drives real Faraday runs."""
from __future__ import annotations

import contextlib
import itertools
import json
import os
import queue
import threading
import time

import pytest

from faraday_ops import acp
from faraday_ops.workbench.model import ModelReply
from tests.test_workbench_runtime import make_runtime

TERMINAL = {"succeeded", "failed", "cancelled"}


def build(tmp_path, responses, *, model=None, **runtime_kwargs):
    workspace = tmp_path / "workspace"
    cfg = {"workbench": {"workspaces": {"roots": [str(workspace)]}}}
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, responses, model=model, cfg=cfg, **runtime_kwargs
    )
    return cfg, runtime, fake, workspace


class Client:
    """A line-oriented JSON-RPC client over real pipes."""

    def __init__(self, cfg, runtime):
        to_r, to_w = os.pipe()
        from_r, from_w = os.pipe()
        self._stdin = os.fdopen(to_r, "r", encoding="utf-8")
        self._stdout = os.fdopen(from_w, "w", encoding="utf-8", buffering=1)
        self._writer = os.fdopen(to_w, "w", encoding="utf-8", buffering=1)
        self._reader = os.fdopen(from_r, "r", encoding="utf-8")
        self.responses: dict[object, dict] = {}
        self._events: dict[object, threading.Event] = {}
        self.requests: queue.Queue = queue.Queue()
        self.notifications: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._ids = itertools.count(1000)
        self.code: int | None = None
        self._server = threading.Thread(target=self._serve, args=(cfg, runtime), daemon=True)
        self._server.start()
        self._pump_thread = threading.Thread(target=self._pump, daemon=True)
        self._pump_thread.start()

    def _serve(self, cfg, runtime) -> None:
        try:
            self.code = acp.serve(cfg, stdin=self._stdin, stdout=self._stdout, runtime=runtime)
        finally:
            with contextlib.suppress(OSError, ValueError):
                self._stdout.close()

    def _pump(self) -> None:
        try:
            for line in self._reader:
                line = line.strip()
                if not line:
                    continue
                message = json.loads(line)
                if "method" in message:
                    if "id" in message:
                        self.requests.put(message)
                    else:
                        self.notifications.put(message)
                    continue
                request_id = message.get("id")
                with self._lock:
                    self.responses[request_id] = message
                    event = self._events.get(request_id)
                if event is not None:
                    event.set()
        except (OSError, ValueError):
            return

    def send_raw(self, text: str) -> None:
        self._writer.write(text)
        self._writer.flush()

    def send(self, message: dict) -> None:
        self.send_raw(json.dumps(message) + "\n")

    def request(self, method: str, params: dict) -> int:
        request_id = next(self._ids)
        self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        return request_id

    def notify(self, method: str, params: dict) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def reply(self, request_id: object, result: dict) -> None:
        self.send({"jsonrpc": "2.0", "id": request_id, "result": result})

    def reply_error(self, request_id: object, code: int, message: str) -> None:
        self.send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})

    def wait_response(self, request_id: object, timeout: float = 10.0) -> dict:
        with self._lock:
            if request_id in self.responses:
                return self.responses[request_id]
            event = self._events.setdefault(request_id, threading.Event())
        if not event.wait(timeout):
            raise AssertionError(f"no response for {request_id!r}")
        with self._lock:
            return self.responses[request_id]

    def next_request(self, timeout: float = 10.0) -> dict:
        return self.requests.get(timeout=timeout)

    def next_notification(self, timeout: float = 10.0, predicate=None) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError("no matching notification")
            message = self.notifications.get(timeout=remaining)
            if predicate is None or predicate(message):
                return message

    def drain_notifications(self) -> list[dict]:
        rows = []
        while True:
            try:
                rows.append(self.notifications.get_nowait())
            except queue.Empty:
                return rows

    def close(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            self._writer.close()
        self._server.join(timeout=15)
        self._pump_thread.join(timeout=5)
        for stream in (self._reader, self._stdin, self._stdout):
            with contextlib.suppress(OSError, ValueError):
                stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def open_session(client: Client, cwd) -> str:
    request_id = client.request("session/new", {"cwd": str(cwd), "mcpServers": []})
    response = client.wait_response(request_id)
    assert "error" not in response, response
    return response["result"]["sessionId"]


def prompt(client: Client, session_id: str, text: str) -> int:
    return client.request(
        "session/prompt",
        {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
    )


def chunks(rows: list[dict]) -> str:
    parts = []
    for row in rows:
        update = (row.get("params") or {}).get("update") or {}
        if update.get("sessionUpdate") == "agent_message_chunk":
            content = update.get("content") or {}
            parts.append(str(content.get("text") or ""))
    return "".join(parts)


def test_initialize_reports_the_agent_capabilities(tmp_path) -> None:
    cfg, runtime, _fake, _workspace = build(tmp_path, [])
    with Client(cfg, runtime) as client:
        request_id = client.request("initialize", {"protocolVersion": 1})
        result = client.wait_response(request_id)["result"]
        assert result["protocolVersion"] == 1
        assert result["agentInfo"]["name"] == "faraday"
        assert result["agentInfo"]["title"] == "Faraday"
        assert result["agentInfo"]["version"]
        assert result["agentCapabilities"]["loadSession"] is False
        assert result["agentCapabilities"]["promptCapabilities"] == {
            "image": False,
            "audio": False,
            "embeddedContext": True,
        }
        assert result["authMethods"] == []


def test_a_workspace_outside_the_allowed_roots_is_refused(tmp_path) -> None:
    cfg, runtime, _fake, _workspace = build(tmp_path, [])
    outside = tmp_path / "outside"
    outside.mkdir()
    with Client(cfg, runtime) as client:
        request_id = client.request("session/new", {"cwd": str(outside), "mcpServers": []})
        response = client.wait_response(request_id)
        assert response["error"]["code"] == -32602
        assert "outside the configured roots" in response["error"]["message"]


def test_a_relative_workspace_is_refused(tmp_path) -> None:
    cfg, runtime, _fake, _workspace = build(tmp_path, [])
    with Client(cfg, runtime) as client:
        request_id = client.request("session/new", {"cwd": "relative/path", "mcpServers": []})
        response = client.wait_response(request_id)
        assert response["error"]["code"] == -32602


def test_a_prompt_streams_an_agent_message_chunk_and_ends(tmp_path) -> None:
    cfg, runtime, _fake, _workspace = build(
        tmp_path, [ModelReply(text="hello there")]
    )
    with Client(cfg, runtime) as client:
        session_id = open_session(client, _workspace)
        request_id = prompt(client, session_id, "say hello")
        response = client.wait_response(request_id)
        assert response["result"]["stopReason"] == "end_turn"
        notifications = client.drain_notifications()
        assert "hello there" in chunks(notifications)


def test_a_write_needs_permission_and_the_file_appears_only_after_allow(tmp_path) -> None:
    cfg, runtime, _fake, workspace = build(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    {"name": "fs_write", "arguments": {"path": "made.txt", "content": "after\n"}}
                ]
            ),
            ModelReply(text="wrote it"),
        ],
    )
    target = workspace / "made.txt"
    with Client(cfg, runtime) as client:
        session_id = open_session(client, workspace)
        request_id = prompt(client, session_id, "write a file")
        request = client.next_request()
        assert request["method"] == "session/request_permission"
        params = request["params"]
        assert params["toolCall"]["status"] == "pending"
        assert {option["optionId"] for option in params["options"]} == {"allow", "reject"}
        assert not target.exists()
        client.reply(request["id"], {"outcome": {"outcome": "selected", "optionId": "allow"}})
        response = client.wait_response(request_id)
        assert response["result"]["stopReason"] == "end_turn"
        assert target.read_text(encoding="utf-8") == "after\n"
        tool_updates = [
            row["params"]["update"]
            for row in client.drain_notifications()
            if row["params"]["update"].get("sessionUpdate") == "tool_call"
        ]
        assert any(update["status"] == "completed" for update in tool_updates)


def test_reject_leaves_no_file_and_the_run_continues(tmp_path) -> None:
    cfg, runtime, _fake, workspace = build(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    {"name": "fs_write", "arguments": {"path": "made.txt", "content": "after\n"}}
                ]
            ),
            ModelReply(text="not written"),
        ],
    )
    target = workspace / "made.txt"
    with Client(cfg, runtime) as client:
        session_id = open_session(client, workspace)
        request_id = prompt(client, session_id, "write a file")
        request = client.next_request()
        client.reply(request["id"], {"outcome": {"outcome": "selected", "optionId": "reject"}})
        response = client.wait_response(request_id)
        assert response["result"]["stopReason"] == "end_turn"
        assert not target.exists()


def test_a_permission_error_reply_does_not_approve(tmp_path) -> None:
    cfg, runtime, _fake, workspace = build(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    {"name": "fs_write", "arguments": {"path": "made.txt", "content": "after\n"}}
                ]
            ),
            ModelReply(text="not written"),
        ],
    )
    target = workspace / "made.txt"
    with Client(cfg, runtime) as client:
        session_id = open_session(client, workspace)
        request_id = prompt(client, session_id, "write a file")
        request = client.next_request()
        client.reply_error(request["id"], -32601, "not supported")
        response = client.wait_response(request_id)
        assert response["result"]["stopReason"] == "end_turn"
        assert not target.exists()


def test_cancel_while_a_permission_waits_cancels_the_run(tmp_path) -> None:
    cfg, runtime, _fake, workspace = build(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    {"name": "fs_write", "arguments": {"path": "made.txt", "content": "after\n"}}
                ]
            ),
            ModelReply(text="should not arrive"),
        ],
    )
    target = workspace / "made.txt"
    with Client(cfg, runtime) as client:
        session_id = open_session(client, workspace)
        request_id = prompt(client, session_id, "write a file")
        client.next_request()
        client.notify("session/cancel", {"sessionId": session_id})
        response = client.wait_response(request_id)
        assert response["result"]["stopReason"] == "cancelled"
        assert not target.exists()


def test_a_question_is_answered_by_the_selected_choice(tmp_path) -> None:
    class AskThenEcho:
        def __init__(self) -> None:
            self.calls = 0

        def chat(self, messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            self.calls += 1
            if self.calls == 1:
                return ModelReply(
                    tool_calls=[
                        {
                            "name": "ask_owner",
                            "arguments": {
                                "question": "Which colour?",
                                "choices": ["red", "blue"],
                            },
                        }
                    ]
                )
            return ModelReply(text="answer: " + str(messages[-1]["content"]))

    cfg, runtime, _fake, workspace = build(tmp_path, [], model=AskThenEcho())
    with Client(cfg, runtime) as client:
        session_id = open_session(client, workspace)
        request_id = prompt(client, session_id, "pick a colour")
        request = client.next_request()
        params = request["params"]
        assert params["toolCall"]["kind"] == "other"
        options = {option["optionId"]: option["name"] for option in params["options"]}
        assert options["choice-0"] == "red"
        assert options["choice-1"] == "blue"
        assert options["reject"] == "Let Faraday decide"
        client.reply(request["id"], {"outcome": {"outcome": "selected", "optionId": "choice-1"}})
        response = client.wait_response(request_id)
        assert response["result"]["stopReason"] == "end_turn"
        assert "blue" in chunks(client.drain_notifications())


def test_a_second_prompt_while_one_runs_is_refused(tmp_path) -> None:
    cfg, runtime, _fake, workspace = build(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    {"name": "fs_write", "arguments": {"path": "made.txt", "content": "after\n"}}
                ]
            ),
            ModelReply(text="done"),
        ],
    )
    with Client(cfg, runtime) as client:
        session_id = open_session(client, workspace)
        first = prompt(client, session_id, "write a file")
        client.next_request()
        second = prompt(client, session_id, "another task")
        response = client.wait_response(second)
        assert response["error"]["code"] == -32600
        client.notify("session/cancel", {"sessionId": session_id})
        assert client.wait_response(first)["result"]["stopReason"] == "cancelled"


def test_a_second_prompt_continues_the_same_faraday_session(tmp_path) -> None:
    class Recording:
        def __init__(self) -> None:
            self.calls: list[list[dict]] = []

        def chat(self, messages, _tools, *, on_delta=None, should_cancel=None):
            del on_delta, should_cancel
            self.calls.append([dict(message) for message in messages])
            return ModelReply(text=f"answer {len(self.calls)}")

    model = Recording()
    cfg, runtime, _fake, workspace = build(tmp_path, [], model=model)
    with Client(cfg, runtime) as client:
        session_id = open_session(client, workspace)
        first = prompt(client, session_id, "first question")
        assert client.wait_response(first)["result"]["stopReason"] == "end_turn"
        second = prompt(client, session_id, "second question")
        assert client.wait_response(second)["result"]["stopReason"] == "end_turn"
        assert any(
            message.get("content") == "answer 1" for message in model.calls[1]
        )


def test_a_malformed_line_is_an_error_and_the_server_continues(tmp_path) -> None:
    cfg, runtime, _fake, _workspace = build(tmp_path, [])
    with Client(cfg, runtime) as client:
        client.send_raw("{this is not json\n")
        parse_error = client.wait_response(None)
        assert parse_error["error"]["code"] == -32700
        request_id = client.request("initialize", {"protocolVersion": 1})
        assert client.wait_response(request_id)["result"]["protocolVersion"] == 1


def test_an_unknown_method_is_reported(tmp_path) -> None:
    cfg, runtime, _fake, _workspace = build(tmp_path, [])
    with Client(cfg, runtime) as client:
        request_id = client.request("session/nope", {})
        response = client.wait_response(request_id)
        assert response["error"]["code"] == -32601


def test_an_unknown_session_is_refused(tmp_path) -> None:
    cfg, runtime, _fake, _workspace = build(tmp_path, [])
    with Client(cfg, runtime) as client:
        request_id = prompt(client, "sess-does-not-exist", "hello")
        response = client.wait_response(request_id)
        assert response["error"]["code"] == -32602


def test_eof_cancels_and_returns_zero(tmp_path) -> None:
    cfg, runtime, _fake, _workspace = build(tmp_path, [])
    client = Client(cfg, runtime)
    request_id = client.request("initialize", {"protocolVersion": 1})
    assert client.wait_response(request_id)["result"]["protocolVersion"] == 1
    client.close()
    assert client.code == 0


@pytest.mark.parametrize(
    "prompt_blocks",
    [[], [{"type": "text", "text": "   "}], [{"type": "audio", "data": "x"}]],
)
def test_an_empty_prompt_is_refused(tmp_path, prompt_blocks) -> None:
    cfg, runtime, _fake, workspace = build(tmp_path, [])
    with Client(cfg, runtime) as client:
        session_id = open_session(client, workspace)
        request_id = client.request(
            "session/prompt", {"sessionId": session_id, "prompt": prompt_blocks}
        )
        response = client.wait_response(request_id)
        assert response["error"]["code"] == -32602

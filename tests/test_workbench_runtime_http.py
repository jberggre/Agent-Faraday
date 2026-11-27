from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from pathlib import Path

from faraday_ops import budget
from faraday_ops.control import server as control_server
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import FakeModel, ModelCancelled, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.store import WorkbenchStore


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float = 10.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self.unix_path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def start(tmp_path: Path, responses, *, model=None):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = WorkbenchStore(tmp_path / "workbench.db")
    bus = EventBus(store)
    fake = model or FakeModel(responses)
    runtime = AgentRuntime(
        {},
        store=store,
        bus=bus,
        model_factory=lambda _cfg, _agent: fake,
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "daemon_budget.json",
    )
    service = WorkbenchService({}, store=store, runtime=runtime)
    socket_path = tmp_path / "control.sock"
    token_path = tmp_path / "control.token"
    server = control_server.make_server(
        {},
        socket_path=socket_path,
        token_path=token_path,
        snapshot_fn=lambda _cfg: {"ok": True, "kind": "snapshot"},
        workbench=service,
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    return (
        server,
        socket_path,
        token_path.read_text(encoding="utf-8").strip(),
        thread,
        workspace,
        runtime,
    )


def request(
    path: Path, route: str, token: str, method: str = "GET", body: dict | None = None
):
    connection = UnixHTTPConnection(path)
    headers = {"Authorization": f"Bearer {token}"}
    encoded = json.dumps(body) if body is not None else None
    if encoded is not None:
        headers["Content-Type"] = "application/json"
    connection.request(method, route, body=encoded, headers=headers)
    response = connection.getresponse()
    raw = response.read().decode("utf-8")
    status = response.status
    connection.close()
    return status, raw


def wait_status(
    path: Path, token: str, run_id: str, wanted: set[str], timeout: float = 6.0
):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, raw = request(path, f"/v1/workbench/runs/{run_id}", token)
        payload = json.loads(raw)
        if status == 200 and payload["run"]["status"] in wanted:
            return payload
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} did not reach {wanted}: {raw}")


class BlockingModel:
    def __init__(self) -> None:
        self.entered = threading.Event()

    def chat(self, _messages, _tools, *, on_delta=None, should_cancel=None):
        del on_delta
        self.entered.set()
        while should_cancel is None or not should_cancel():
            time.sleep(0.01)
        raise ModelCancelled("cancelled over HTTP")


def test_run_status_and_sse_replay_a_terminal_run(tmp_path: Path) -> None:
    server, socket_path, token, thread, workspace, _runtime = start(
        tmp_path,
        [
            ModelReply(
                tool_calls=[{"name": "fs_read", "arguments": {"path": "note.txt"}}]
            ),
            ModelReply(text="finished over HTTP"),
        ],
    )
    try:
        (workspace / "note.txt").write_text("socket hello\n", encoding="utf-8")
        status, raw = request(
            socket_path,
            "/v1/workbench/runs",
            token,
            "POST",
            {"prompt": "read it", "workspace": str(workspace)},
        )
        assert status == 200
        started = json.loads(raw)
        run_id = started["run_id"]
        payload = wait_status(socket_path, token, run_id, {"succeeded"})
        assert payload["run"]["status"] == "succeeded"
        assert [event["seq"] for event in payload["events"]] == sorted(
            event["seq"] for event in payload["events"]
        )
        assert len(payload["events"]) < 200
        assert any(event["kind"] == "run.done" for event in payload["events"])

        status, raw = request(
            socket_path, f"/v1/workbench/runs/{run_id}/events?after=0", token
        )
        assert status == 200
        replayed = json.loads(raw)["events"]
        assert replayed[0]["kind"] == "run.started"
        assert replayed[-1]["kind"] == "run.done"

        connection = UnixHTTPConnection(socket_path)
        connection.request(
            "GET",
            f"/v1/workbench/events?run_id={run_id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        response = connection.getresponse()
        assert response.status == 200
        stream = response.read().decode("utf-8")
        connection.close()
        assert "event: run.done" in stream
        assert "event: run.started" in stream
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_approval_over_http_and_idempotent_cancel(tmp_path: Path) -> None:
    server, socket_path, token, thread, workspace, runtime = start(
        tmp_path,
        [
            ModelReply(
                tool_calls=[
                    {
                        "name": "fs_write",
                        "arguments": {"path": "made.txt", "content": "after\n"},
                    }
                ]
            ),
            ModelReply(text="approved write"),
        ],
    )
    try:
        started = json.loads(
            request(
                socket_path,
                "/v1/workbench/runs",
                token,
                "POST",
                {"prompt": "write", "workspace": str(workspace)},
            )[1]
        )
        run_id = started["run_id"]
        waiting = wait_status(socket_path, token, run_id, {"awaiting_approval"})
        approval = waiting["approvals"][0]
        assert not (workspace / "made.txt").exists()
        status, raw = request(
            socket_path,
            f"/v1/workbench/runs/{run_id}/approvals/{approval['id']}",
            token,
            "POST",
            {"approved": True},
        )
        assert status == 200, raw
        wait_status(socket_path, token, run_id, {"succeeded"})
        assert (workspace / "made.txt").read_text(encoding="utf-8") == "after\n"

        cancel_model = BlockingModel()
        runtime.model_factory = lambda _cfg, _agent: cancel_model
        started = json.loads(
            request(
                socket_path,
                "/v1/workbench/runs",
                token,
                "POST",
                {"prompt": "block", "workspace": str(workspace)},
            )[1]
        )
        cancel_id = started["run_id"]
        assert cancel_model.entered.wait(timeout=2)
        status, raw = request(
            socket_path, f"/v1/workbench/runs/{cancel_id}/cancel", token, "POST", {}
        )
        assert status == 200, raw
        second_status, second_raw = request(
            socket_path, f"/v1/workbench/runs/{cancel_id}/cancel", token, "POST", {}
        )
        assert second_status == 200
        assert json.loads(second_raw)["ok"] is True
        cancelled = wait_status(socket_path, token, cancel_id, {"cancelled"})
        assert cancelled["run"]["status"] == "cancelled"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_the_console_gateway_follows_a_run_to_its_done_event(tmp_path: Path) -> None:
    """The console's stream must be the live SSE route, not the JSON replay.

    Following `/runs/<id>/events` parsed the whole JSON replay as one event with
    no kind, so the console never saw `run.done`, gave up at once and showed an
    empty failed turn while the run kept going on the server.
    """
    from faraday_ops.tui.app import ConsoleGateway
    from faraday_ops.workbench.client import WorkbenchClient

    server, socket_path, _token, thread, workspace, _runtime = start(
        tmp_path, [ModelReply(text="hello from the console")]
    )
    try:
        client = WorkbenchClient(
            socket_path=socket_path, token_path=tmp_path / "control.token", timeout=3.0
        )
        gateway = ConsoleGateway({}, client=client)
        started = gateway.start_run({"prompt": "hi", "workspace": str(workspace)})
        run_id = started["run_id"]
        kinds = []
        terminal = {}
        for event in gateway.stream_run(run_id):
            kinds.append(event.get("kind"))
            if event.get("kind") == "run.done":
                terminal = event.get("data") or {}
                break
        assert "run.done" in kinds, kinds
        assert terminal.get("status") == "succeeded"
        assert "hello from the console" in str(terminal.get("text") or "")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

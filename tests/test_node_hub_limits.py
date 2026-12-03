"""Hub jobs expire, stay small, and a long publish is waited for in rounds."""
from __future__ import annotations

import pytest

from faraday_ops.node import hub as hub_mod
from faraday_ops.node.hub import Hub, HubClient, HubError


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_hub():
    clock = Clock()
    hub = Hub(clock=clock)
    hub.register({"name": "n1"})
    return hub, clock


def test_a_pending_job_expires_and_is_never_handed_out_later():
    hub, clock = make_hub()
    job = hub.enqueue("n1", "deploy", {"site": "x"}, timeout_s=10)
    clock.now += 11
    assert hub.claim("n1") is None
    waited = hub.wait(job.id, timeout=0)
    assert waited["state"] == "failed"
    assert waited["payload"] == {}


def test_a_running_job_fails_after_its_timeout():
    hub, clock = make_hub()
    job = hub.enqueue("n1", "deploy", {"site": "x"}, timeout_s=10)
    assert hub.claim("n1")["id"] == job.id
    clock.now += 11
    waited = hub.wait(job.id, timeout=0)
    assert waited["state"] == "failed"
    assert "timed out" in waited["error"]


def test_the_payload_is_dropped_once_a_node_has_claimed_the_job():
    hub, _clock = make_hub()
    job = hub.enqueue("n1", "deploy", {"site": "x"}, timeout_s=10)
    assert hub.claim("n1")["payload"] == {"site": "x"}
    assert hub.wait(job.id, timeout=0)["payload"] == {}


def test_a_result_over_one_megabyte_fails_the_job():
    hub, _clock = make_hub()
    job = hub.enqueue("n1", "ping", {}, timeout_s=10)
    hub.claim("n1")
    done = hub.complete(job.id, ok=True, result={"blob": "y" * 2_000_000})
    assert done["state"] == "failed"
    assert "too large" in done["error"]
    assert done["result"] is None


def test_register_refuses_capabilities_that_are_not_a_list():
    hub = Hub()
    with pytest.raises(HubError):
        hub.register({"name": "n1", "capabilities": "deploy"})


def test_the_client_keeps_waiting_in_rounds_of_at_most_thirty_seconds(monkeypatch):
    waits: list[int] = []
    states = iter(["running", "running", "done"])

    def call(self, method, path, payload=None, *, timeout=None):
        if path == "/node/enqueue":
            return {"job": {"id": "job-1"}}
        waits.append(int(path.rsplit("wait=", 1)[1]))
        return {"job": {"state": next(states), "result": {"ok": True}}}

    monkeypatch.setattr(HubClient, "_call", call)
    result = HubClient("http://127.0.0.1:1", "t").run("n1", "deploy", {}, timeout=75)
    assert result == {"ok": True}
    assert len(waits) == 3
    assert max(waits) <= hub_mod.MAX_WAIT_S


def test_a_non_ascii_bearer_token_is_a_401_not_a_dropped_connection():
    import socket

    from faraday_ops.node.hub import HubServer

    server = HubServer(port=0, token="owner-token")
    host, port = server.start()
    try:
        raw = b"GET /node/whoami HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer \xc3\xa9\r\nConnection: close\r\n\r\n"
        with socket.create_connection((host, port), timeout=5) as sock:
            sock.sendall(raw)
            reply = b""
            while chunk := sock.recv(4096):
                reply += chunk
        assert reply.startswith(b"HTTP/1.1 401"), reply[:80]
    finally:
        server.close()

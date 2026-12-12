"""The hub side: a token-gated TCP server that a node long-polls.

The control service owns a Unix socket because its only client is the owner's
browser on this machine. A node is a different machine, so this is the one
place Faraday listens on TCP. It still refuses anything without a bearer
token, it is off unless `faraday node listen` runs, it binds loopback unless
told otherwise, and it accepts exactly one kind of work: a job the node already
knows how to run.

Two roles (see `identity`): the owner token may do everything; a node token may
only register, claim and complete jobs as the node it was issued for. Enqueue,
results, the node list and issuing tokens are owner-only.

Nothing here executes on the hub. `enqueue` records a job, the node collects it,
and the result comes back as JSON.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import identity

# The agent accepts at most 40 MiB of decoded site files; the hub need not read more.
MAX_BODY = 40 * 1024 * 1024
READ_TIMEOUT_S = 15
MAX_JOBS = 200
MAX_WAIT_S = 30.0
DEFAULT_JOB_TIMEOUT_S = 60.0
MAX_JOB_TIMEOUT_S = 900.0
MAX_RESULT_BYTES = 1024 * 1024
JOB_KINDS = ("ping", "deploy", "sites", "stop", "desktop")


class HubError(RuntimeError):
    """A node request that cannot be served. The message is safe to print."""


@dataclass
class Job:
    id: str
    node: str
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)
    state: str = "pending"  # pending | running | done | failed
    result: dict[str, Any] | None = None
    error: str = ""
    created_at: str = field(default_factory=identity.now)
    timeout_s: float = DEFAULT_JOB_TIMEOUT_S
    started: float = 0.0  # clock reading when it was enqueued, then when it was claimed

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "node": self.node,
            "kind": self.kind,
            "payload": self.payload,
            "state": self.state,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at,
        }


class Hub:
    """Jobs, the node registry and the long-poll handshake, without a socket."""

    def __init__(self, *, clock: Any = None) -> None:
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._nodes: dict[str, dict[str, Any]] = {}

    def _expire(self) -> None:
        """Fail a job that outlived its timeout; the caller holds the lock."""
        now = self._clock()
        for job in self._jobs.values():
            if job.state in {"pending", "running"} and now - job.started > job.timeout_s:
                job.error = (
                    "timed out before a node took it" if job.state == "pending" else "timed out while running"
                )
                job.state = "failed"
                job.payload = {}
                job.result = None

    # -- registry ------------------------------------------------------
    @staticmethod
    def node_id_for(payload: dict[str, Any]) -> str:
        """The node id a registration payload names."""
        name = identity.clean_name(payload.get("name"), identity.default_node_name())
        return identity.clean_name(payload.get("node_id"), name)

    def job_node(self, job_id: str) -> str | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.node if job else None

    def register(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = identity.clean_name(payload.get("name"), identity.default_node_name())
        node_id = self.node_id_for(payload)
        capabilities = payload.get("capabilities") or []
        if not isinstance(capabilities, list):
            raise HubError("capabilities must be a list")
        record = {
            "node_id": node_id,
            "name": name,
            "platform": str(payload.get("platform") or ""),
            "machine": str(payload.get("machine") or ""),
            "arch": str(payload.get("arch") or ""),
            "python": str(payload.get("python") or ""),
            "hostname": str(payload.get("hostname") or ""),
            "address": str(payload.get("address") or ""),
            "capabilities": [str(item) for item in capabilities],
            "first_seen": identity.now(),
            "last_seen": identity.now(),
            "online": True,
        }
        with self._cond:
            previous = self._nodes.get(node_id) or {}
            record["first_seen"] = previous.get("first_seen") or record["first_seen"]
            self._nodes[node_id] = record
            self._cond.notify_all()
        self._persist()
        return dict(record)

    def nodes(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(row) for row in self._nodes.values()]

    def _persist(self) -> None:
        """Merge the live registry into the file so `faraday node list` works offline."""
        with self._lock:
            snapshot = {key: dict(value) for key, value in self._nodes.items()}
        payload = identity.load_registry()
        payload["nodes"].update(snapshot)
        payload["updated_at"] = identity.now()
        try:
            identity.save_registry(payload)
        except OSError:
            # A read-only home must not break a live session.
            pass

    # -- jobs ----------------------------------------------------------
    def enqueue(
        self, node: str, kind: str, payload: dict[str, Any] | None = None, *, timeout_s: float | None = None
    ) -> Job:
        wanted = identity.clean_name(node)
        if not wanted:
            raise HubError("a node name is required")
        if kind not in JOB_KINDS:
            raise HubError(f"unknown job kind {kind!r}; choose one of {', '.join(JOB_KINDS)}")
        with self._cond:
            if wanted not in self._nodes:
                known = ", ".join(sorted(self._nodes)) or "none"
                raise HubError(f"no node named {wanted!r} has registered; known: {known}")
            limit = DEFAULT_JOB_TIMEOUT_S if timeout_s is None else max(1.0, min(float(timeout_s), MAX_JOB_TIMEOUT_S))
            job = Job(
                id=f"job-{uuid.uuid4().hex[:12]}",
                node=wanted,
                kind=kind,
                payload=dict(payload or {}),
                timeout_s=limit,
                started=self._clock(),
            )
            self._jobs[job.id] = job
            self._order.append(job.id)
            while len(self._order) > MAX_JOBS:
                self._jobs.pop(self._order.pop(0), None)
            self._cond.notify_all()
            return job

    def claim(self, node: str, *, wait: float = 0.0) -> dict[str, Any] | None:
        """The next pending job for `node`, waiting up to `wait` seconds."""
        wanted = identity.clean_name(node)
        deadline = time.monotonic() + max(0.0, min(float(wait), MAX_WAIT_S))
        with self._cond:
            while True:
                self._expire()
                for job_id in self._order:
                    job = self._jobs.get(job_id)
                    if job and job.node == wanted and job.state == "pending":
                        job.state = "running"
                        job.started = self._clock()
                        claimed = job.as_dict()
                        job.payload = {}  # the node has it; the hub need not keep a copy
                        return claimed
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(min(remaining, 1.0))

    def complete(self, job_id: str, *, ok: bool, result: dict[str, Any] | None, error: str = "") -> dict[str, Any]:
        with self._cond:
            job = self._jobs.get(job_id)
            if job is None:
                raise HubError(f"unknown job {job_id!r}")
            if ok and result is not None and len(json.dumps(result, default=str)) > MAX_RESULT_BYTES:
                ok, result, error = False, None, "the result was too large (over 1 MB)"
            job.state = "done" if ok else "failed"
            job.result = result if ok else None
            job.error = "" if ok else (error or "the node reported a failure")
            self._cond.notify_all()
            return job.as_dict()

    def wait(self, job_id: str, *, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.0, min(float(timeout), MAX_WAIT_S))
        with self._cond:
            while True:
                self._expire()
                job = self._jobs.get(job_id)
                if job is None:
                    raise HubError(f"unknown job {job_id!r}")
                if job.state in {"done", "failed"}:
                    return job.as_dict()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return job.as_dict()
                self._cond.wait(min(remaining, 1.0))


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, *, hub: Hub, token: str, node_for_token=None) -> None:
        super().__init__(address, handler)
        self.hub = hub
        self.token = token
        self.node_for_token = node_for_token or identity.node_for_token


class _Handler(BaseHTTPRequestHandler):
    server_version = "FaradayNodeHub"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    # An idle or half-sent request is dropped instead of holding a thread.
    timeout = READ_TIMEOUT_S

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    # -- plumbing ------------------------------------------------------
    def _send(self, status: int, payload: dict[str, Any] | None) -> None:
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _principal(self) -> tuple[str, str] | None:
        """("owner", "") for the owner token, ("node", id) for a node token, else None."""
        header = self.headers.get("Authorization") or ""
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer":
            return None
        given = value.strip()
        if not given:
            return None
        if self.server.token and secrets.compare_digest(
            given.encode("utf-8", "replace"), self.server.token.encode("utf-8", "replace")
        ):
            return ("owner", "")
        node_id = self.server.node_for_token(given)
        return ("node", node_id) if node_id else None

    def _may_act_as(self, principal: tuple[str, str], node_id: str) -> bool:
        role, own = principal
        return role == "owner" or (role == "node" and own == identity.clean_name(node_id))

    def _forbidden(self) -> None:
        self.close_connection = True
        self._send(403, {"ok": False, "error": "forbidden for this token"})

    def _body(self) -> dict[str, Any]:
        raw_length = (self.headers.get("Content-Length") or "").strip()
        if raw_length and not raw_length.isdigit():
            self.close_connection = True
            raise HubError("bad Content-Length")
        length = int(raw_length or 0)
        if length > MAX_BODY:
            self.close_connection = True
            raise HubError("request body too large")
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HubError("body is not JSON") from exc
        if not isinstance(parsed, dict):
            raise HubError("body must be a JSON object")
        return parsed

    # -- routes --------------------------------------------------------
    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        params = {}
        for pair in query.split("&"):
            key, _, value = pair.partition("=")
            if key:
                params[key] = value
        if path == "/node/health":
            self._send(200, {"ok": True, "service": "faraday-node-hub"})
            return
        principal = self._principal()
        if principal is None:
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            if path == "/node/whoami":
                self._send(200, {"ok": True, "role": principal[0], "node_id": principal[1]})
                return
            if path == "/node/jobs":
                node = params.get("node") or ""
                if not self._may_act_as(principal, node):
                    self._forbidden()
                    return
                wait = float(params.get("wait") or 0)
                job = self.server.hub.claim(node, wait=wait)
                self._send(200 if job else 204, {"ok": True, "job": job} if job else None)
                return
            if principal[0] != "owner":
                self._forbidden()
                return
            if path.startswith("/node/results/"):
                job_id = path[len("/node/results/") :].strip("/")
                timeout = float(params.get("wait") or 0)
                self._send(200, {"ok": True, "job": self.server.hub.wait(job_id, timeout=timeout)})
                return
            if path == "/node/nodes":
                self._send(200, {"ok": True, "nodes": self.server.hub.nodes()})
                return
        except (HubError, ValueError) as exc:
            self._send(400, {"ok": False, "error": str(exc)})
            return
        self._send(404, {"ok": False, "error": f"unknown route {path}"})

    def do_POST(self) -> None:
        path = self.path.partition("?")[0]
        principal = self._principal()
        if principal is None:
            self.close_connection = True
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            body = self._body()
            if path == "/node/register":
                if not self._may_act_as(principal, self.server.hub.node_id_for(body)):
                    self._forbidden()
                    return
                self._send(200, {"ok": True, "node": self.server.hub.register(body)})
                return
            if path.startswith("/node/jobs/") and path.endswith("/result"):
                job_id = path[len("/node/jobs/") : -len("/result")].strip("/")
                owner_node = self.server.hub.job_node(job_id)
                if principal[0] != "owner" and (
                    owner_node is None or not self._may_act_as(principal, owner_node)
                ):
                    self._forbidden()
                    return
                ok = bool(body.get("ok"))
                result = body.get("result") if isinstance(body.get("result"), dict) else None
                job = self.server.hub.complete(
                    job_id, ok=ok, result=result, error=str(body.get("error") or "")
                )
                self._send(200, {"ok": True, "job": job})
                return
            if principal[0] != "owner":
                self._forbidden()
                return
            if path == "/node/issue":
                node_id = identity.clean_name(body.get("node_id") or body.get("name"))
                if not node_id:
                    raise HubError("a node name is required")
                token = identity.issue_node_token(node_id)
                self._send(200, {"ok": True, "node_id": node_id, "token": token})
                return
            if path == "/node/enqueue":
                raw_timeout = body.get("timeout_s")
                job = self.server.hub.enqueue(
                    str(body.get("node") or ""),
                    str(body.get("kind") or ""),
                    body.get("payload") if isinstance(body.get("payload"), dict) else {},
                    timeout_s=float(raw_timeout) if isinstance(raw_timeout, (int, float)) else None,
                )
                self._send(200, {"ok": True, "job": job.as_dict()})
                return
        except HubError as exc:
            self._send(400, {"ok": False, "error": str(exc)})
            return
        self._send(404, {"ok": False, "error": f"unknown route {path}"})


class HubServer:
    """`faraday node listen`: the listening half, for the owner to run."""

    def __init__(self, *, host: str = "127.0.0.1", port: int = identity.DEFAULT_PORT, token: str | None = None) -> None:
        self.host = host
        self.port = int(port)
        self.token = token if token is not None else identity.read_token_or_create()
        self.hub = Hub()
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> tuple[str, int]:
        self._server = _Server((self.host, self.port), _Handler, hub=self.hub, token=self.token)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, name="faraday-node-hub", daemon=True)
        self._thread.start()
        return self.host, self.port

    def serve_forever(self) -> None:
        if self._server is None:
            self.start()
        assert self._server is not None
        self._server.serve_forever()

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


class HubClient:
    """The owner's side: enqueue a job and wait for the node's answer."""

    def __init__(self, base_url: str, token: str | None = None, *, timeout: float = 45.0) -> None:
        self.base_url = str(base_url).rstrip("/")
        self.token = token if token is not None else identity.read_token()
        self.timeout = timeout

    def _call(self, method: str, path: str, payload: dict[str, Any] | None = None, *, timeout: float | None = None):
        url = f"{self.base_url}{path}"
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(url, data=data, method=method)
        request.add_header("Accept", "application/json")
        request.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urlopen(request, timeout=timeout or self.timeout) as response:
                raw = response.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            error = HubError(f"the hub answered {exc.code}: {detail[:200]}")
            error.status = exc.code  # type: ignore[attr-defined]
            raise error from exc
        except URLError as exc:
            raise HubError(f"cannot reach the hub at {self.base_url}: {exc.reason}") from exc
        return json.loads(raw or b"{}")

    def nodes(self) -> list[dict[str, Any]]:
        return list(self._call("GET", "/node/nodes").get("nodes") or [])

    def issue(self, node_id: str) -> dict[str, Any]:
        """Owner token only: a token that may act only as `node_id`."""
        return dict(self._call("POST", "/node/issue", {"node_id": node_id}))

    def whoami(self) -> dict[str, Any]:
        return dict(self._call("GET", "/node/whoami"))

    def run(self, node: str, kind: str, payload: dict[str, Any] | None = None, *, timeout: float = 45.0) -> dict[str, Any]:
        queued = self._call(
            "POST",
            "/node/enqueue",
            {"node": node, "kind": kind, "payload": payload or {}, "timeout_s": timeout},
        )
        job_id = str((queued.get("job") or {}).get("id") or "")
        if not job_id:
            raise HubError("the hub did not return a job id")
        deadline = time.monotonic() + timeout
        job: dict[str, Any] = {}
        while True:
            # The hub holds a wait for at most MAX_WAIT_S, so a long job is waited for in rounds.
            round_s = max(1, int(min(MAX_WAIT_S, deadline - time.monotonic())))
            waited = self._call("GET", f"/node/results/{job_id}?wait={round_s}", timeout=round_s + 10)
            job = waited.get("job") or {}
            if job.get("state") in {"done", "failed"} or time.monotonic() >= deadline:
                break
        if job.get("state") != "done":
            raise HubError(job.get("error") or f"{kind} did not finish ({job.get('state')})")
        return dict(job.get("result") or {})


__all__ = ["JOB_KINDS", "Hub", "HubClient", "HubError", "HubServer"]

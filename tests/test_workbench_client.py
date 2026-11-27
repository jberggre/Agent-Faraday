import json
import socketserver
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from faraday_ops.workbench.client import WorkbenchClient, WorkbenchClientError


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/workbench/bootstrap":
            self._send(200, {"ok": True, "version": "0.1"})
        elif self.path == "/stream":
            body = b'retry: 1000\n\nevent: run.started\nid: 1\ndata: {"seq": 1}\n\n'
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/ndjson":
            body = b'{"seq": 2}\n'
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/bad":
            self._send(400, {"ok": False, "error": {"code": "bad", "message": "no"}})
        else:
            self._send(
                404, {"ok": False, "error": {"code": "missing", "message": "missing"}}
            )

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self._send(200, {"ok": True, "echo": body})


class UnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False


def start(tmp_path: Path):
    socket_path = tmp_path / "control.sock"
    token_path = tmp_path / "control.token"
    token_path.write_text("test-token", encoding="utf-8")
    server = UnixServer(str(socket_path), Handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    return (
        server,
        WorkbenchClient(socket_path=socket_path, token_path=token_path),
        thread,
    )


def test_client_get_post_and_error(tmp_path):
    server, client, thread = start(tmp_path)
    try:
        assert client.get("/v1/workbench/bootstrap")["version"] == "0.1"
        assert client.post("/v1/workbench/preferences", {"wallpaper": "off"})[
            "echo"
        ] == {"wallpaper": "off"}
        with pytest.raises(WorkbenchClientError) as error:
            client.get("/bad")
        assert error.value.status == 400
        assert error.value.payload["error"]["code"] == "bad"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_client_stream_reads_sse_and_ndjson(tmp_path):
    server, client, thread = start(tmp_path)
    try:
        assert list(client.stream("/stream")) == [{"seq": 1}]
        assert list(client.stream("/ndjson")) == [{"seq": 2}]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

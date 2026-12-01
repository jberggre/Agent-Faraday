"""A local model call can be stopped while the server says nothing."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from faraday_ops.workbench.model import ModelCancelled, OllamaModel, OpenAICompatModel


@pytest.fixture(params=["before headers", "between lines"])
def silent(request):
    """A server that takes the request and then says nothing for a long time."""
    gone = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if request.param == "between lines":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"message": {"content": "Hel"}}).encode() + b"\n")
                self.wfile.flush()
            # Reading returns nothing once the other side has hung up.
            self.connection.settimeout(20)
            try:
                if not self.connection.recv(1):
                    gone.set()
            except OSError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", gone
    server.shutdown()
    server.server_close()


def models(host):
    ollama = OllamaModel.__new__(OllamaModel)
    ollama.cfg, ollama.agent, ollama.model, ollama.host, ollama.timeout_s = {}, "builder", "m", host, 30
    return ollama


def test_a_silent_call_ends_soon_after_it_is_asked_to(silent):
    host, gone = silent
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    began = time.monotonic()
    with pytest.raises(ModelCancelled):
        models(host).chat([{"role": "user", "content": "x"}], [], should_cancel=stop.is_set)
    assert time.monotonic() - began < 3
    assert gone.wait(3)  # the server is told, so it stops working on it


def test_an_openai_style_local_server_too(silent):
    host, _gone = silent
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    model = OpenAICompatModel({}, base_url=host, model="m")
    began = time.monotonic()
    with pytest.raises(ModelCancelled):
        model.chat([{"role": "user", "content": "x"}], [], should_cancel=stop.is_set)
    assert time.monotonic() - began < 3


def test_no_watcher_is_left_behind():
    before = threading.active_count()
    for _ in range(5):
        with pytest.raises(Exception):
            models("http://127.0.0.1:9").chat([], [], should_cancel=lambda: False)
    time.sleep(0.6)
    assert threading.active_count() <= before + 1

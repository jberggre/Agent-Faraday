"""The setup step says whether a model can answer, without asking one."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from faraday_ops.workbench import modelcheck


@pytest.fixture
def ollama():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(reply[0])

        def log_message(self, *_args):
            pass

    seen, reply = [], [json.dumps({"models": [{"name": "small:4b"}, {"name": "plain:latest"}]}).encode()]
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen, reply
    server.shutdown()
    server.server_close()


def cfg(host, model, **section):
    return {"models": {"local_ollama_host": host}, "workbench": {"runtime": {"model": model, **section}}}


@pytest.mark.parametrize(("model", "ready"), [("small:4b", True), ("plain", True), ("small", False), ("small:9b", False)])
def test_a_local_model_must_really_be_there(ollama, model, ready):
    host, seen, _reply = ollama
    done, hint = modelcheck.status(cfg(host, model))
    assert done is ready
    assert hint == ("" if ready else f"In a terminal, run: ollama pull {model}")
    assert seen == ["/api/tags"]  # looked up, never loaded


def test_ollama_not_running_is_said_plainly():
    done, hint = modelcheck.status(cfg("http://127.0.0.1:9", "small:4b"))
    assert not done and "not answering" in hint


@pytest.mark.parametrize("raw", [b"not json", b"[]", b'{"models": [1, null]}'])
def test_an_odd_answer_is_not_ready_and_not_a_crash(ollama, raw):
    host, _seen, reply = ollama
    reply[0] = raw
    assert modelcheck.status(cfg(host, "small:4b"))[0] is False


def test_no_model_chosen():
    done, hint = modelcheck.status({})
    assert not done and "faraday models suggest" in hint


def test_a_hosted_model_needs_its_key(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SOME_TEST_KEY", raising=False)
    hosted = cfg("", "big", provider="openai", base_url="https://example.com/v1", api_key_env="SOME_TEST_KEY", free_tier=True)
    done, hint = modelcheck.status(hosted)
    assert not done and "SOME_TEST_KEY" in hint
    monkeypatch.setenv("SOME_TEST_KEY", "x")
    assert modelcheck.status(hosted) == (True, "")


def test_a_ready_fallback_is_enough(ollama):
    host, _seen, _reply = ollama
    both = cfg(host, "missing:1b", fallbacks=[{"provider": "ollama", "model": "small:4b"}])
    assert modelcheck.status(both) == (True, "")


def test_local_llama_cpp_model_must_be_listed(ollama):
    ok_cfg = {
        "models": {"local_llama_host": "http://127.0.0.1:8080/v1"},
        "workbench": {"runtime": {"provider": "llama_cpp", "model": "qwen4:35b-a3b"}},
    }
    assert modelcheck.status(ok_cfg, openai_installed=lambda _u: {"qwen4:35b-a3b"}) == (True, "")
    done, hint = modelcheck.status(ok_cfg, openai_installed=lambda _u: {"deepseek-r1:14b"})
    assert done is False and "qwen4:35b-a3b" in hint
    down, down_hint = modelcheck.status(
        ok_cfg,
        openai_installed=lambda _u: (_ for _ in ()).throw(OSError("refused")),
    )
    assert down is False and "not answering" in down_hint

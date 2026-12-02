"""A key lent to one site: added outside the sandbox, on one kind of request, and never seen by the command."""
from __future__ import annotations

import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
from pathlib import Path

import pytest

from faraday_ops.workbench import egress_keys, egress_run
from faraday_ops.workbench.egress_keys import BadRequest, Key, Scrub, parse, request
from faraday_ops.workbench.egress_proxy import EgressProxy, Limits
from faraday_ops.workbench.egress_rules import EgressError
from test_egress_proxy import (
    _close_quietly, _connect_unix, _fake_resolve, _local_connect_factory, _LocalTCPServer, _LogRecorder, _recv_all, policy,
)
from test_egress_run import call, cfg, ctx, home, needs_bwrap  # noqa: F401

MADE_UP = "made-up-key-" + "0123456789abcdef"  # nothing real
AT = chr(64)
KEY = Key("a.com", "EXAMPLE_KEY", value=MADE_UP)


def head(line="GET http://a.com/v1/x?q=1 HTTP/1.1", *headers):
    return "\r\n".join([line, *headers]).encode("latin-1")


# -- the owner's settings ------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw",
    [
        ["a.com"], "a.com", {"a.com": "EXAMPLE_KEY"}, {"a.com": {}}, {"a.com": {"secret": "has space"}},
        {"*.a.com": {"secret": "K"}}, {"a.com:8443": {"secret": "K"}}, {"127.0.0.1": {"secret": "K"}},
        {"http://a.com": {"secret": "K"}}, {"a.com": {"secret": "K", "header": "Host"}},
        {"a.com": {"secret": "K", "header": "a b"}}, {"a.com": {"secret": "K", "format": "Bearer"}},
        {"a.com": {"secret": "K", "format": "{key}{key}"}}, {"a.com": {"secret": "K", "format": "x\r\ny: {key}"}},
        {"a.com": {"secret": "K", "methods": ["CONNECT"]}}, {"a.com": {"secret": "K", "methods": []}},
        {"a.com": {"secret": "K", "paths": ["v1"]}}, {"a.com": {"secret": "K", "paths": ["/a/../b"]}},
        {"a.com": {"secret": "K", "paths": []}}, {"a.com": {"secret": "K", "value": "typed here"}},
        {"a.com": {"secret": "K", "header": "Content-Length"}},
    ],
)
def test_odd_settings_are_an_error(raw):
    with pytest.raises(EgressError):
        parse(raw)


def test_plain_settings_are_read():
    found = parse({"A.com.": {"secret": "EXAMPLE_KEY", "header": "x-api-key", "format": "{key}", "methods": ["GET"], "paths": ["/v1/"]}})
    assert found["a.com"] == Key("a.com", "EXAMPLE_KEY", "x-api-key", "{key}", ("GET",), ("/v1/",))
    assert parse(None) == {} == parse({})


@pytest.mark.parametrize("value", ["", "short", "has a space inside", "line\nbreak-long", "x" * 5000, "ünïcödé-key"])
def test_an_odd_value_is_refused_and_never_shown(value):
    with pytest.raises(EgressError) as caught:
        egress_keys.loaded([Key("a.com", "EXAMPLE_KEY")], {"EXAMPLE_KEY": value})
    assert "EXAMPLE_KEY" in str(caught.value) and (not value or value not in str(caught.value))


def test_a_key_does_not_print_itself():
    assert MADE_UP not in repr(KEY) and MADE_UP not in str([KEY]) and MADE_UP not in KEY.words()


# -- one request -----------------------------------------------------------------------------------------

def test_the_key_goes_on_and_the_commands_own_identity_comes_off():
    made = request(
        head(
            "POST http://a.com/v1/x HTTP/1.1", "Host: evil.com", "Authorization: Bearer mine", "Cookie: a=b", "X-Api-Key: y",
            "Accept: */*", "Connection: X-Extra, Authorization", "X-Extra: 1", "Content-Length: 3", "Accept-Encoding: gzip",
            "X-HTTP-Method-Override: DELETE", "x_api_key: z", "Proxy-Authorization: p",
        ),
        {"a.com": KEY},
    )
    lines = made.head.decode().split("\r\n")
    assert lines[0] == "POST /v1/x HTTP/1.1" and lines[1] == "Host: a.com"
    assert lines.count(f"Authorization: Bearer {MADE_UP}") == 1
    assert "Accept: */*" in lines and "Accept-Encoding: identity" in lines and "Content-Length: 3" in lines
    text = made.head.decode().lower()
    for gone in ("evil.com", "mine", "cookie", "x-extra", "override", "x_api_key", "gzip", "proxy-auth"):
        assert gone not in text
    assert made.body_bytes == 3 and lines[-2:] == ["", ""]


def test_a_key_in_another_header_replaces_the_commands_own_in_any_case():
    key = Key("a.com", "K", "X-Token", "{key}", value=MADE_UP)
    made = request(head("GET http://a.com/ HTTP/1.1", "x-TOKEN: mine"), {"a.com": key}).head.decode()
    assert "mine" not in made and f"X-Token: {MADE_UP}" in made


@pytest.mark.parametrize(
    "raw",
    [
        head("GET http://b.com/ HTTP/1.1"), head("GET https://a.com/ HTTP/1.1"), head("GET /v1 HTTP/1.1"),
        head("GET http://a.com:8443/ HTTP/1.1"), head(f"GET http://x{AT}a.com/ HTTP/1.1"), head(f"GET http://a.com{AT}b.com/ HTTP/1.1"),
        head("GET http://a.com?x/ HTTP/1.1"), head("GET http://a.com/#f HTTP/1.1"), head("GET http://a.com/ HTTP/2"),
        head("GET  http://a.com/ HTTP/1.1"), head("DELETE http://a.com/ HTTP/1.1"), head("TRACE http://a.com/ HTTP/1.1"),
        head("GET http://a.com/ HTTP/1.1", "A: b\nC: d"), head("GET http://a.com/ HTTP/1.1", "Bad Name: x"),
        head("GET http://a.com/ HTTP/1.1", " folded"), head("GET http://a.com/ HTTP/1.1", "Transfer-Encoding: chunked"),
        head("POST http://a.com/ HTTP/1.1", "Content-Length: 1", "Content-Length: 1"),
        head("POST http://a.com/ HTTP/1.1", "Content-Length: -1"), head("POST http://a.com/ HTTP/1.1", "Content-Length: 1, 2"),
        head("GET http://a.com/ HTTP/1.1", *[f"H{n}: x" for n in range(65)]), head("GET http://a.com/" + "a" * 3000 + " HTTP/1.1"),
        head("GET http://a.com/\x00 HTTP/1.1"), head("GET http://a.com/é HTTP/1.1"), head("GET http://[::1]/ HTTP/1.1"),
        head("GET http://127.0.0.1/ HTTP/1.1"), b"", b"\r\n",
    ],
)
def test_a_request_with_two_meanings_or_another_site_is_refused(raw):
    with pytest.raises(BadRequest):
        request(raw, {"a.com": KEY})


@pytest.mark.parametrize(
    ("path", "ok"),
    [
        ("/v1/x", True), ("/v1", True), ("/v1/x?next=/v2", True), ("/v10", False), ("/v2/x", False), ("/v1/../v2", False),
        ("/v1/%2e%2e/v2", False), ("/v1//x", False), ("/v1/./x", False), ("/", False), ("/v1\\..\\v2", False),
    ],
)
def test_paths_the_owner_did_not_name_are_refused(path, ok):
    key = Key("a.com", "K", paths=("/v1",), value=MADE_UP)
    if ok:
        assert request(head(f"GET http://a.com{path} HTTP/1.1"), {"a.com": key})
    else:
        with pytest.raises(BadRequest):
            request(head(f"GET http://a.com{path} HTTP/1.1"), {"a.com": key})


@pytest.mark.parametrize("size", [1, 2, 3, 7, 1000])
def test_the_key_is_blanked_however_it_is_split(size):
    data = b"before " + MADE_UP.encode() + b" made-up " + MADE_UP.encode() * 2 + b" made-up-key-"
    scrub = Scrub(KEY)
    out = b"".join(scrub.feed(data[n : n + size]) for n in range(0, len(data), size)) + scrub.feed(b"", end=True)
    assert MADE_UP.encode() not in out and len(out) == len(data)
    assert out.startswith(b"before ***") and out.endswith(b" made-up-key-")


def test_plain_text_is_not_held_back():
    assert Scrub(KEY).feed(b"data: hello\n\n") == b"data: hello\n\n"


# -- through the proxy, with a real certificate -------------------------------------------------------------

@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    if shutil.which("openssl") is None:
        pytest.skip("no openssl")
    folder = tmp_path_factory.mktemp("cert")
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=a.com",
         "-addext", "subjectAltName=DNS:a.com", "-keyout", "k.pem", "-out", "c.pem"],
        cwd=folder, check=True, capture_output=True,
    )
    return folder


@pytest.fixture
def short():
    folder = Path(tempfile.mkdtemp(prefix="ek-", dir="/tmp"))
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


class Site:
    """A stand-in for a.com over real TLS. `answer(request bytes) -> response bytes`."""

    def __init__(self, certificate, answer):
        self.got: list[bytes] = []
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(certificate / "c.pem", certificate / "k.pem")
        self._answer = answer
        self.server = _LocalTCPServer(self._serve)

    def _serve(self, conn):
        try:
            with self._context.wrap_socket(conn, server_side=True) as secure:
                secure.settimeout(3)
                data = b""
                while b"\r\n\r\n" not in data:
                    data += secure.recv(4096)
                top, _, body = data.partition(b"\r\n\r\n")
                for line in top.split(b"\r\n"):
                    if line.lower().startswith(b"content-length:"):
                        while len(body) < int(line.split(b":")[1]):
                            body += secure.recv(4096)
                self.got.append(top + b"\r\n\r\n" + body)
                secure.sendall(self._answer(self.got[-1]))
        except OSError:
            pass


OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi"


def ask(certificate, short, raw, *, answer=lambda _r: OK, trusted=True, allowed=("a.com",), key=KEY, limits=None):
    site = Site(certificate, answer)
    resolve, _ = _fake_resolve(["93.184.216.34"])
    logs = _LogRecorder()
    context = ssl.create_default_context(cafile=str(certificate / "c.pem")) if trusted else None
    with site.server as server:
        connect, calls = _local_connect_factory(server.port)
        with EgressProxy(
            "r", policy(list(allowed)), short / "p", resolve=resolve, connect=connect, log=logs, keys={key.host: key}, tls=context,
            limits=limits or Limits(head_s=1, idle_s=2),
        ) as proxy:
            sock = _connect_unix(short / "p" / "proxy.sock")
            sock.settimeout(5)
            try:
                sock.sendall(raw)
                reply = _recv_all(sock)
            finally:
                _close_quietly(sock)
            entry = logs.wait_for(1)[0]
            assert proxy.stats()["tunnels"] == 0
    return reply, site.got, entry, calls


def test_the_site_gets_the_key_and_the_command_gets_the_answer(certificate, short):
    reply, got, entry, calls = ask(
        certificate, short, head("POST http://a.com/v1 HTTP/1.1", "Content-Length: 5") + b"\r\n\r\nhello"
    )
    assert reply == OK
    assert f"Authorization: Bearer {MADE_UP}".encode() in got[0] and got[0].endswith(b"\r\n\r\nhello")
    assert calls[0][:2] == ("93.184.216.34", 443)
    assert entry["decision"] == "allow" and entry["key"] == "EXAMPLE_KEY" and entry["bytes_out"] == 5
    assert MADE_UP not in str(entry)


def test_a_site_whose_certificate_is_not_trusted_never_gets_the_key(certificate, short):
    reply, got, entry, _ = ask(certificate, short, head() + b"\r\n\r\n", trusted=False)
    assert b" 502 " in reply.split(b"\r\n")[0] and got == [] and entry["decision"] == "deny"


def test_a_certificate_for_another_name_never_gets_the_key(certificate, short):
    key = Key("b.com", "EXAMPLE_KEY", value=MADE_UP)
    reply, got, _e, _c = ask(certificate, short, head("GET http://b.com/ HTTP/1.1") + b"\r\n\r\n", allowed=("b.com",), key=key)
    assert b" 502 " in reply.split(b"\r\n")[0] and got == []


def test_a_key_is_no_permission_by_itself(certificate, short):
    reply, got, _e, _c = ask(certificate, short, head() + b"\r\n\r\n", allowed=("b.com",))
    assert b" 403 " in reply.split(b"\r\n")[0] and got == []


def test_an_echoed_key_is_blanked(certificate, short):
    echo = lambda r: b"HTTP/1.1 200 OK\r\nX-Echo: " + MADE_UP.encode() + b"\r\n\r\n" + r  # noqa: E731
    reply, _g, _e, _c = ask(certificate, short, head() + b"\r\n\r\n", answer=echo)
    assert MADE_UP.encode() not in reply and reply.count(b"*" * len(MADE_UP)) == 2


def test_a_redirect_is_handed_back_and_not_followed(certificate, short):
    away = b"HTTP/1.1 302 Found\r\nLocation: http://evil.com/\r\nContent-Length: 0\r\n\r\n"
    reply, got, _e, calls = ask(certificate, short, head() + b"\r\n\r\n", answer=lambda _r: away)
    assert reply == away and len(got) == 1 and len(calls) == 1


def test_a_second_request_hidden_after_the_first_is_refused(certificate, short):
    reply, got, _e, _c = ask(certificate, short, head() + b"\r\n\r\n" + head("DELETE http://a.com/all HTTP/1.1") + b"\r\n\r\n")
    assert b" 413 " in reply.split(b"\r\n")[0] and got == []


def test_plain_http_to_a_site_without_a_key_is_refused_with_why(certificate, short):
    reply, got, _e, _c = ask(certificate, short, head("GET http://b.com/ HTTP/1.1") + b"\r\n\r\n", allowed=("a.com", "b.com"))
    assert b" 405 " in reply.split(b"\r\n")[0] and b"https only" in reply and got == []


def test_limits_hold_for_keyed_requests_too(certificate, short):
    big = lambda _r: b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * 500_000  # noqa: E731
    reply, _g, entry, _c = ask(certificate, short, head() + b"\r\n\r\n", answer=big, limits=Limits(head_s=1, idle_s=2, bytes_each=100_000))
    assert len(reply) < 300_000 and entry["reason"] == "bytes limit"


def test_the_ordinary_tunnel_still_works_and_carries_no_key(certificate, short):
    received = []
    resolve, _ = _fake_resolve(["93.184.216.34"])
    with _LocalTCPServer(lambda c: received.append(_recv_all(c))) as server:
        connect, _ = _local_connect_factory(server.port)
        with EgressProxy("r", policy(["a.com:8443"]), short / "p", resolve=resolve, connect=connect, keys={"a.com": KEY}):
            sock = _connect_unix(short / "p" / "proxy.sock")
            sock.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
            assert b" 200 " in sock.recv(200)
            sock.sendall(b"plain")
            sock.shutdown(socket.SHUT_WR)
            _recv_all(sock)
            _close_quietly(sock)
    assert received == [b"plain"]


# -- in a run ----------------------------------------------------------------------------------------------

def keyed(tmp_path, *listed, secret=MADE_UP, **more):
    settings = cfg(*listed)
    settings["workbench"]["egress"]["keys"] = {"a.com": {"secret": "EXAMPLE_KEY", **more}}
    (tmp_path / "secrets.env").write_text(f"EXAMPLE_KEY={secret}\n" if secret else "")
    settings["offload"] = {"secrets_file": str(tmp_path / "secrets.env")}
    return settings


def test_a_key_is_lent_only_when_named_and_is_always_asked_about(tmp_path):
    settings = keyed(tmp_path, "a.com")
    named = egress_run.sites(settings, {"sites": ["a.com"]})
    assert [k.host for k in named.keys] == ["a.com"] and named.new == ("a.com",)
    unnamed = egress_run.sites(settings, {})
    assert unnamed.keys == () and unnamed.new == ()
    assert egress_run.sites(settings, {"sites": ["a.com:8443"]}).keys == ()


def test_the_owner_sees_which_key_and_the_model_never_its_value(tmp_path):
    from faraday_ops.workbench.tools import ToolRegistry

    settings = keyed(tmp_path, methods=["GET"], paths=["/v1/"])
    shown = ToolRegistry().preview("shell_run", {"argv": ["true"], "network": True, "sites": ["a.com"]}, ctx(tmp_path, settings))
    assert "using your key EXAMPLE_KEY for a.com (GET under /v1/)" in shown.reason
    text = str(ToolRegistry().tool_definitions(settings)) + str(shown)
    assert "http://" in text and MADE_UP not in text


def test_broken_key_settings_mean_no_network(tmp_path):
    settings = keyed(tmp_path)
    settings["workbench"]["egress"]["keys"] = {"a.com": {"secret": "K", "format": "nothing"}}
    result = call(ctx(tmp_path, settings), sites=["a.com"])
    assert not result.ok and "format" in result.error


@needs_bwrap
def test_a_missing_key_stops_the_command_before_it_runs(tmp_path):
    settings = keyed(tmp_path, secret="")
    result = call(ctx(tmp_path, settings), sites=["a.com"])
    assert not result.ok and "not in your secrets file" in result.error


@needs_bwrap
def test_a_command_uses_the_key_and_cannot_find_it(tmp_path, certificate, monkeypatch):
    site = Site(certificate, lambda r: b"HTTP/1.1 200 OK\r\n\r\n" + r)
    resolve, _ = _fake_resolve(["93.184.216.34"])
    context = ssl.create_default_context(cafile=str(certificate / "c.pem"))
    code = (
        "import os, glob, urllib.request\n"
        "print(urllib.request.urlopen('http://a.com/v1', timeout=5).read().decode())\n"
        "print(dict(os.environ))\n"
        "for p in glob.glob('/proc/[0-9]*/environ') + glob.glob('/proc/[0-9]*/cmdline') + glob.glob('/run/**', recursive=True):\n"
        "    try: print(open(p, 'rb').read())\n"
        "    except OSError: pass\n"
    )
    from faraday_ops.workbench.tools import ToolRegistry
    from test_egress_run import PY

    with site.server as server:
        connect, _ = _local_connect_factory(server.port)
        monkeypatch.setattr(
            egress_run, "EgressProxy",
            lambda *a, **k: EgressProxy(*a, resolve=resolve, connect=connect, tls=context, **k),
        )
        result = ToolRegistry().call(
            "shell_run", {"argv": [PY, "-c", code], "network": True, "sites": ["a.com"]}, ctx(tmp_path, keyed(tmp_path), run_id="r")
        )
    assert result.ok, result.output
    assert f"Bearer {MADE_UP}".encode() in site.got[0]
    assert MADE_UP not in result.output and MADE_UP not in str(result.data) and "****" in result.output
    log = next((tmp_path / "home").rglob("egress.jsonl")).read_text()
    assert MADE_UP not in log and '"key": "EXAMPLE_KEY"' in log


@needs_bwrap
def test_unattended_a_key_is_never_lent_even_for_a_listed_site(tmp_path):
    from test_egress_run import _unattended

    refused, text, payload = _unattended(tmp_path, keyed(tmp_path, "a.com"), sites=["a.com"])
    assert refused == ["network: shell_run"] and "declined" in text
    assert payload["approvals"][0]["keys"] == ["your key EXAMPLE_KEY for a.com (GET, HEAD, POST)"]


def test_no_thread_is_left_behind():
    assert not [t for t in threading.enumerate() if t.name.startswith("egress-proxy-")]


@pytest.mark.parametrize("form", ["upper", "percent", "base64", "urlsafe"])
@pytest.mark.parametrize("size", [1, 5, 4000])
def test_the_forms_an_echo_takes_are_blanked_too(form, size):
    import base64
    from urllib.parse import quote

    value = "a+b/c=" + "Zz9" * 8
    said = {
        "upper": value.upper(), "percent": quote(value, safe=""), "base64": base64.b64encode(value.encode()).decode(),
        "urlsafe": base64.urlsafe_b64encode(value.encode()).decode(),
    }[form].encode()
    scrub = Scrub(Key("a.com", "K", value=value))
    data = b"x=" + said + b"&y=1"
    out = b"".join(scrub.feed(data[n : n + size]) for n in range(0, len(data), size)) + scrub.feed(b"", end=True)
    assert out == b"x=" + b"*" * len(said) + b"&y=1"


@pytest.mark.parametrize("encoding", ["Content-Encoding: gzip", "content-encoding: br", "Transfer-Encoding: gzip, chunked"])
def test_a_compressed_answer_is_not_passed_on(certificate, short, encoding):
    answer = f"HTTP/1.1 200 OK\r\n{encoding}\r\n\r\n".encode() + b"packed-secret"
    reply, _g, entry, _c = ask(certificate, short, head() + b"\r\n\r\n", answer=lambda _r: answer)
    assert b" 502 " in reply.split(b"\r\n")[0] and b"packed-secret" not in reply and entry["reason"] == "compressed answer"


def test_a_chunked_answer_and_a_slow_head_pass(certificate, short):
    answer = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nhi\r\n0\r\n\r\n"
    reply, _g, _e, _c = ask(certificate, short, head() + b"\r\n\r\n", answer=lambda _r: answer)
    assert reply == answer


def test_an_answer_without_an_end_to_its_head_is_bounded(certificate, short):
    reply, _g, entry, _c = ask(certificate, short, head() + b"\r\n\r\n", answer=lambda _r: b"HTTP/1.1 200 OK\r\nA: " + b"x" * 200_000)
    assert b" 502 " in reply.split(b"\r\n")[0] and entry["reason"] == "answer head too large"

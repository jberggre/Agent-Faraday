"""The loopback workbench host: owner gate, bundle, proxy, traversal."""
from __future__ import annotations

import http.client
import json
import socket
import threading
from pathlib import Path

import pytest

from faraday_ops.workbench import host as host_mod


@pytest.fixture()
def app_root(tmp_path):
    root = tmp_path / "bundle"
    (root / "media").mkdir(parents=True)
    (root / "index.html").write_text(
        "<!doctype html><html><head><title>Faraday</title></head>"
        '<body class="fw-standalone"><section id="faraday-view"></section>'
        '<script type="module" src="/faraday/assets/app.js"></script></body></html>',
        encoding="utf-8",
    )
    (root / "app.js").write_text('export const app = "workbench";\n', encoding="utf-8")
    (root / "workbench.css").write_text("body{background:#080c15}\n", encoding="utf-8")
    (root / "media" / "manifest.webmanifest").write_text("{}", encoding="utf-8")
    (root / "media" / "faraday-mark-32.png").write_bytes(b"test favicon bytes")
    (tmp_path / "secret.txt").write_text("not for the page", encoding="utf-8")
    return root


class _Upstream:
    """A tiny Unix-socket server that answers like the control service."""

    def __init__(self, sock_path: Path) -> None:
        self.sock_path = sock_path
        self.seen: list[dict] = []
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(str(sock_path))
        self._server.listen(8)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            with conn:
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                lines = data.split(b"\r\n\r\n")[0].decode("latin-1").split("\r\n")
                method, target, _ = lines[0].split(" ")
                headers = {}
                for line in lines[1:]:
                    name, _, value = line.partition(":")
                    headers[name.strip().lower()] = value.strip()
                # Read the body too: replying first and closing resets the
                # host's send on some runs.
                want = int(headers.get("content-length") or 0)
                have = len(data.split(b"\r\n\r\n", 1)[1]) if b"\r\n\r\n" in data else 0
                while have < want:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    have += len(chunk)
                self.seen.append({"method": method, "target": target, "headers": headers})
                if target.startswith("/v1/workbench/bootstrap"):
                    payload = {"ok": True, "version": "0.2", "features": {"chat": True}}
                else:
                    payload = {"ok": True, "target": target}
                body = json.dumps(payload).encode()
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\n".encode()
                    + b"\r\n"
                    + body
                )

    def close(self) -> None:
        self._server.close()


def _request(port, method, path, *, cookie=None, host=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    sent = {"Host": host or f"127.0.0.1:{port}"}
    if cookie:
        sent["Cookie"] = f"{host_mod.COOKIE_NAME}={cookie}"
    if headers:
        sent.update(headers)
    conn.request(method, path, headers=sent)
    response = conn.getresponse()
    body = response.read()
    headers_out = {name.lower(): value for name, value in response.getheaders()}
    conn.close()
    return response.status, headers_out, body


@pytest.fixture()
def served(app_root, tmp_path):
    upstream = _Upstream(tmp_path / "control.sock")
    token = tmp_path / "control.token"
    token.write_text("test-token\n", encoding="utf-8")
    instance = host_mod.WorkbenchHost(
        app_root=app_root, socket_path=upstream.sock_path, token_path=token
    )
    instance.start()
    yield instance, upstream
    instance.close()
    upstream.close()


def test_healthz_is_open_and_names_the_bundle(served):
    instance, _ = served

    status, _, body = _request(instance.port, "GET", "/healthz")

    assert status == 200
    assert json.loads(body)["host"] == "faraday-workbench"


def test_the_app_shell_is_refused_without_the_launch_capability(served):
    instance, _ = served

    status, _, body = _request(instance.port, "GET", "/faraday/")

    assert status == 403
    assert b"owner-only" in body


def test_the_launch_url_grants_an_httponly_cookie(served):
    instance, _ = served

    status, headers, _ = _request(
        instance.port, "GET", f"/faraday/?k={instance.nonce}"
    )

    assert status == 302
    assert headers["location"] == "/faraday/"
    assert "httponly" in headers["set-cookie"].lower()
    assert "samesite=strict" in headers["set-cookie"].lower()


def test_the_app_shell_is_this_repositorys_bundle(served):
    instance, _ = served

    status, headers, body = _request(
        instance.port, "GET", "/faraday/", cookie=instance.session
    )

    assert status == 200
    assert headers["content-type"].startswith("text/html")
    page = body.decode()
    assert 'id="faraday-view"' in page
    assert "/faraday/assets/app.js" in page


def test_the_app_page_is_owner_only_and_served_as_html(served, app_root):
    (app_root / "app.html").write_text(
        '<!doctype html><html><body><main id="faraday-app"></main></body></html>',
        encoding="utf-8",
    )
    instance, _ = served

    status, _, _ = _request(instance.port, "GET", "/faraday/app.html")
    assert status == 403

    status, headers, body = _request(
        instance.port, "GET", "/faraday/app.html", cookie=instance.session
    )
    assert status == 200
    assert headers["content-type"].startswith("text/html")
    assert b'id="faraday-app"' in body


def test_assets_are_served_from_the_bundle(served):
    instance, _ = served

    status, headers, body = _request(
        instance.port, "GET", "/faraday/assets/app.js", cookie=instance.session
    )
    assert status == 200
    assert headers["content-type"].startswith("text/javascript")
    assert b"workbench" in body

    status, headers, body = _request(
        instance.port,
        "GET",
        "/faraday/assets/media/manifest.webmanifest",
        cookie=instance.session,
    )
    assert status == 200
    assert headers["content-type"].startswith("application/manifest+json")


def test_favicon_uses_the_existing_faraday_mark(served):
    instance, _ = served

    status, headers, body = _request(
        instance.port, "GET", "/favicon.ico", cookie=instance.session
    )

    assert status == 200
    assert headers["content-type"] == "image/png"
    assert body == b"test favicon bytes"


def test_a_traversal_cannot_leave_the_bundle(served):
    instance, _ = served

    for path in (
        "/faraday/assets/../secret.txt",
        "/faraday/assets/%2e%2e/secret.txt",
        "/faraday/assets/../../secret.txt",
    ):
        status, _, body = _request(instance.port, "GET", path, cookie=instance.session)
        assert status == 404, path
        assert b"not for the page" not in body


def test_an_unknown_extension_is_not_served(served, app_root):
    (app_root / "notes.txt").write_text("private", encoding="utf-8")
    instance, _ = served

    status, _, body = _request(
        instance.port, "GET", "/faraday/assets/notes.txt", cookie=instance.session
    )

    assert status == 404
    assert b"private" not in body


def test_a_foreign_host_header_is_refused(served):
    instance, _ = served

    status, _, body = _request(
        instance.port,
        "GET",
        "/faraday/",
        cookie=instance.session,
        host="attacker.example",
    )

    assert status == 403
    assert b"unexpected Host" in body


def test_the_api_is_proxied_to_the_control_socket_with_the_token(served):
    instance, upstream = served

    status, _, body = _request(
        instance.port,
        "GET",
        "/admin/api/faraday/workbench/bootstrap",
        cookie=instance.session,
    )

    assert status == 200
    assert json.loads(body)["version"] == "0.2"
    assert upstream.seen[-1]["target"] == "/v1/workbench/bootstrap"
    assert upstream.seen[-1]["headers"]["authorization"] == "Bearer test-token"
    assert "test-token" not in body.decode()


def test_the_api_is_not_proxied_without_the_cookie(served):
    instance, upstream = served
    before = len(upstream.seen)

    status, _, _ = _request(
        instance.port, "GET", "/admin/api/faraday/workbench/bootstrap"
    )

    assert status == 403
    assert len(upstream.seen) == before


def test_the_token_never_appears_in_a_static_response(served):
    instance, _ = served

    _, _, body = _request(
        instance.port, "GET", "/faraday/assets/app.js", cookie=instance.session
    )

    assert b"test-token" not in body


def test_a_missing_token_is_a_named_proxy_refusal(app_root, tmp_path):
    upstream = _Upstream(tmp_path / "control.sock")
    instance = host_mod.WorkbenchHost(
        app_root=app_root,
        socket_path=upstream.sock_path,
        token_path=tmp_path / "absent.token",
    )
    instance.start()
    try:
        status, _, body = _request(
            instance.port,
            "GET",
            "/admin/api/faraday/workbench/bootstrap",
            cookie=instance.session,
        )
    finally:
        instance.close()
        upstream.close()

    assert status == 502
    assert "control token is missing" in body.decode()


def test_the_launch_url_carries_a_capability_and_the_plain_url_does_not(served):
    instance, _ = served

    assert "?k=" in instance.url()
    assert instance.url(launch=False).endswith("/faraday/")
    assert instance.control_ready() == {"socket": True, "token": True}


# -- B5/B12: the loopback host refuses cross-origin writes --------------------


def _host_request(port, method, path, *, cookie=None, headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    sent = {"Host": f"127.0.0.1:{port}"}
    if cookie:
        sent["Cookie"] = f"{host_mod.COOKIE_NAME}={cookie}"
    sent.update(headers or {})
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for name, value in sent.items():
        conn.putheader(name, value)
    conn.endheaders(body)
    response = conn.getresponse()
    data = response.read()
    conn.close()
    return response.status, data


def test_a_cross_origin_post_is_refused(served) -> None:
    instance, upstream = served
    before = len(upstream.seen)
    body = b'{"prompt": "x"}'
    for headers in (
        {"Origin": "http://127.0.0.1:1"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "same-site"},
        {},
    ):
        status, _ = _host_request(
            instance.port,
            "POST",
            "/admin/api/faraday/workbench/runs",
            cookie=instance.session,
            headers={**headers, "Content-Type": "application/json", "Content-Length": str(len(body))},
            body=body,
        )
        assert status == 403, headers
    assert len(upstream.seen) == before


def test_a_same_origin_json_post_is_proxied(served) -> None:
    instance, upstream = served
    body = b'{"prompt": "x"}'
    for headers in (
        {"Origin": f"http://127.0.0.1:{instance.port}"},
        {"Sec-Fetch-Site": "same-origin"},
    ):
        status, _ = _host_request(
            instance.port,
            "POST",
            "/admin/api/faraday/workbench/runs",
            cookie=instance.session,
            headers={**headers, "Content-Type": "application/json", "Content-Length": str(len(body))},
            body=body,
        )
        assert status == 200, headers
    assert upstream.seen[-1]["method"] == "POST"


def test_a_proxied_body_must_be_json(served) -> None:
    instance, upstream = served
    before = len(upstream.seen)
    body = b'{"prompt": "x"}'
    status, _ = _host_request(
        instance.port,
        "POST",
        "/admin/api/faraday/workbench/runs",
        cookie=instance.session,
        headers={
            "Origin": f"http://127.0.0.1:{instance.port}",
            "Content-Type": "text/plain",
            "Content-Length": str(len(body)),
        },
        body=body,
    )
    assert status == 415
    assert len(upstream.seen) == before


def test_a_negative_content_length_is_refused(served) -> None:
    instance, upstream = served
    before = len(upstream.seen)
    status, _ = _host_request(
        instance.port,
        "POST",
        "/admin/api/faraday/workbench/runs",
        cookie=instance.session,
        headers={
            "Origin": f"http://127.0.0.1:{instance.port}",
            "Content-Type": "application/json",
            "Content-Length": "-1",
        },
    )
    assert status == 400
    assert len(upstream.seen) == before


def test_the_launch_nonce_is_single_use(served) -> None:
    instance, _ = served
    first, _ = _host_request(instance.port, "GET", f"/faraday/?k={instance.nonce}")
    assert first == 302
    again, _ = _host_request(instance.port, "GET", f"/faraday/?k={instance.nonce}")
    assert again == 403


def test_a_refused_body_is_not_read_as_the_next_request(served) -> None:
    instance, _upstream = served
    body = b'{"path": "/x"}'
    conn = http.client.HTTPConnection("127.0.0.1", instance.port, timeout=5)
    try:
        conn.putrequest("POST", "/admin/api/faraday/workbench/projects", skip_host=True)
        conn.putheader("Host", f"127.0.0.1:{instance.port}")
        conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        response = conn.getresponse()
        assert response.status == 403
        response.read()
        assert response.will_close or conn.sock is None or conn.sock.recv(1) == b""
    finally:
        conn.close()


def test_a_refused_body_is_drained_so_the_close_is_clean(served) -> None:
    """Closing with unread data sends a reset, and macOS then drops the 403 the client has not read yet."""
    instance, _upstream = served
    body = b"x" * 32768
    with socket.create_connection(("127.0.0.1", instance.port), timeout=5) as sock:
        sock.sendall(
            b"POST /admin/api/faraday/workbench/projects HTTP/1.1\r\n"
            + f"Host: 127.0.0.1:{instance.port}\r\n".encode()
            + b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        received = b""
        while chunk := sock.recv(65536):
            received += chunk
    assert b" 403 " in received.split(b"\r\n", 1)[0]


def test_unauthorized_browser_page_requests_return_owner_only_html(served, app_root) -> None:
    (app_root / "app.html").write_text(
        '<!doctype html><html><body><main id="faraday-app"></main></body></html>',
        encoding="utf-8",
    )
    (app_root / "live.html").write_text(
        '<!doctype html><html><body><main id="faraday-live"></main></body></html>',
        encoding="utf-8",
    )
    instance, _ = served
    html_headers = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}

    for path in ("/", "/faraday/", "/faraday/app.html", "/faraday/live.html"):
        status, headers, body = _request(
            instance.port, "GET", path, headers=html_headers
        )
        assert status == 403, path
        assert headers["content-type"].startswith("text/html"), path
        assert headers["cache-control"] == "no-store", path
        page = body.decode("utf-8")
        assert 'lang="en"' in page
        assert '<meta name="viewport"' in page
        assert "color-scheme" in page
        assert "<style>" in page
        assert "<script" not in page.lower()
        assert "<link" not in page.lower()
        assert "http://" not in page.lower() and "https://" not in page.lower()
        assert "<title>Open Faraday from its link</title>" in page
        assert (
            "This page belongs to the person who runs Faraday on this computer. "
            "For their safety it opens only from a fresh link."
        ) in page
        assert "Run this in a terminal to get one:" in page
        assert "<pre>faraday app</pre>" in page


def test_unauthorized_api_non_html_and_non_get_keep_json(served, app_root) -> None:
    (app_root / "app.html").write_text("<html></html>", encoding="utf-8")
    (app_root / "live.html").write_text("<html></html>", encoding="utf-8")
    instance, _ = served
    cases = [
        ("GET", "/admin/api/faraday/workbench/bootstrap", {"Accept": "text/html"}),
        ("GET", "/admin/api/faraday/page.html", {"Accept": "text/html"}),
        ("GET", "/", {}),
        ("GET", "/faraday/app.html", {}),
        ("GET", "/faraday/live.html", {"Accept": "application/json"}),
        ("POST", "/faraday/app.html", {"Accept": "text/html"}),
        ("HEAD", "/faraday/app.html", {"Accept": "text/html"}),
    ]
    for method, path, headers in cases:
        status, headers_out, body = _request(
            instance.port, method, path, headers=headers
        )
        assert status == 403, (method, path, headers)
        assert headers_out["content-type"] == "application/json", (method, path)
        assert headers_out["cache-control"] == "no-store", (method, path)
        if method == "HEAD":
            assert body == b""
        else:
            payload = json.loads(body)
            assert payload["ok"] is False
            assert "owner-only" in payload["reason"]


def test_unauthorized_html_ignores_query_markup_and_wrong_key_and_closes(served) -> None:
    instance, _ = served
    html_headers = {"Accept": "text/html"}

    plain_status, _, plain_body = _request(
        instance.port, "GET", "/faraday/", headers=html_headers
    )
    markup_status, _, markup_body = _request(
        instance.port,
        "GET",
        "/faraday/?next=<img+src=x+onerror=alert(1)>",
        headers=html_headers,
    )
    wrong_key_status, _, wrong_key_body = _request(
        instance.port,
        "GET",
        "/faraday/?k=definitely-wrong",
        headers=html_headers,
    )
    assert plain_status == markup_status == wrong_key_status == 403
    assert b"<img" not in markup_body
    assert b"onerror" not in markup_body
    assert b"definitely-wrong" not in wrong_key_body
    assert plain_body == markup_body == wrong_key_body

    conn = http.client.HTTPConnection("127.0.0.1", instance.port, timeout=5)
    try:
        conn.request(
            "GET",
            "/faraday/",
            headers={"Host": f"127.0.0.1:{instance.port}", "Accept": "text/html"},
        )
        response = conn.getresponse()
        assert response.status == 403
        response.read()
        assert response.will_close or conn.sock is None or conn.sock.recv(1) == b""
    finally:
        conn.close()


def test_authorized_page_request_with_html_accept_is_unchanged(served, app_root) -> None:
    (app_root / "app.html").write_text(
        '<!doctype html><html><body><main id="faraday-app"></main></body></html>',
        encoding="utf-8",
    )
    (app_root / "live.html").write_text(
        '<!doctype html><html><body><main id="faraday-live"></main></body></html>',
        encoding="utf-8",
    )
    instance, _ = served
    html_headers = {"Accept": "text/html"}

    for path, marker in (
        ("/", b'id="faraday-view"'),
        ("/faraday/", b'id="faraday-view"'),
        ("/faraday/app.html", b'id="faraday-app"'),
        ("/faraday/live.html", b'id="faraday-live"'),
    ):
        status, headers, body = _request(
            instance.port, "GET", path, cookie=instance.session, headers=html_headers
        )
        assert status == 200, path
        assert headers["content-type"].startswith("text/html"), path
        assert marker in body, path


def test_woff2_fonts_served_with_font_mime_only_to_owner(served, app_root) -> None:
    fonts_dir = app_root / "media" / "fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    font_bytes = b"wOF2-test-font-payload"
    (fonts_dir / "inter-latin.woff2").write_bytes(font_bytes)
    instance, _ = served

    denied_status, _, _ = _request(instance.port, "GET", "/faraday/assets/media/fonts/inter-latin.woff2")
    assert denied_status == 403

    status, headers, body = _request(
        instance.port,
        "GET",
        "/faraday/assets/media/fonts/inter-latin.woff2",
        cookie=instance.session,
    )
    assert status == 200
    assert headers["content-type"] == "font/woff2"
    assert body == font_bytes


def test_app_html_and_tokens_load_only_local_bundled_assets() -> None:
    workbench = Path(__file__).resolve().parents[1] / "web" / "workbench"
    app_html = (workbench / "app.html").read_text(encoding="utf-8")
    app_tokens = (workbench / "app-tokens.css").read_text(encoding="utf-8")
    assert "http://" not in app_html.lower() and "https://" not in app_html.lower()
    assert "http://" not in app_tokens.lower() and "https://" not in app_tokens.lower()
    for font_file in (
        "inter-latin.woff2",
        "inter-latin-500.woff2",
        "inter-latin-600.woff2",
        "inter-latin-700.woff2",
        "jetbrains-mono-latin.woff2",
    ):
        assert (workbench / "media" / "fonts" / font_file).is_file(), font_file
        assert font_file in app_tokens


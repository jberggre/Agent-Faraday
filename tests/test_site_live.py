"""The live preview of a locally hosted site: why it used to be blank, and the self-contained page that replaces it."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from faraday_ops.workbench import site_live

PAGE = b"""<!doctype html><html><head><link rel="stylesheet" href="/assets/site.css"><script src="/assets/site.js"></script></head>
<body><h1>Prickly</h1><img src="/assets/logo.png"><a href="/shop">shop</a></body></html>"""
FILES = {
    "/": (PAGE, "text/html"),
    "/assets/site.css": (b"h1{color:#c33}", "text/css"),
    "/assets/site.js": (b"window.x=1", "application/javascript"),
    "/assets/logo.png": (b"\x89PNGfake", "image/png"),
}


@pytest.fixture
def site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body, kind = FILES.get(self.path, (b"", ""))
            if not kind:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            # What the real web app sends: the App is on another port, so this blocks a plain iframe.
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Content-Security-Policy", "default-src 'self'")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()
    server.server_close()


def test_the_page_is_returned_as_one_self_contained_document(site):
    result = site_live.build(site)
    assert result["found"] is True
    html = result["html"]
    assert "<style>h1{color:#c33}</style>" in html
    assert "window.x=1" in html
    assert "data:image/png;base64," in html
    assert "/assets/site.css" not in html


def test_the_frame_blocking_headers_are_not_part_of_the_result(site):
    result = site_live.build(site)
    assert "headers" not in result
    assert "X-Frame-Options" not in result["html"]


def test_only_this_computer_is_ever_fetched():
    for url in ("http://example.com/", "http://192.168.1.5:8123/", "https://127.0.0.1/", "http://user:pw@127.0.0.1/", "file:///etc/passwd"):
        result = site_live.build(url)
        assert result["found"] is False
        assert result["reason"] == "not_local"


def test_a_server_that_is_not_running_says_how_to_start_it():
    result = site_live.build("http://127.0.0.1:9/", start_hint="npm run dev")
    assert result["found"] is False
    assert result["reason"] == "not_running"
    assert "npm run dev" in result["note"]


def test_no_serve_address_explains_there_is_nothing_to_show():
    result = site_live.build("", name="Faraday Public")
    assert result["found"] is False
    assert result["reason"] == "no_server"
    assert "Faraday Public" in result["note"]


def test_a_large_asset_is_left_as_it_was_not_inlined(site, monkeypatch):
    monkeypatch.setattr(site_live, "MAX_FILE_BYTES", 5)
    result = site_live.build(site)
    assert "/assets/site.css" in result["html"]
    assert any("site.css" in s for s in result["skipped"])


def test_a_script_that_builds_image_tags_does_not_break_the_preview(site):
    """The real web app has `<img src="/' + product.image + '">` inside a script; that is not a URL to fetch."""
    FILES["/"] = (PAGE + b"""<script>card.innerHTML = '<img src="/' + escapeHtml(product.image) + '" alt="">';</script>""", "text/html")
    try:
        result = site_live.build(site)
    finally:
        FILES["/"] = (PAGE, "text/html")
    assert result["found"] is True
    assert "escapeHtml(product.image)" in result["html"]
    assert "data:image/png;base64," in result["html"]

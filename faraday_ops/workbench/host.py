"""Serve this repository's workbench web app on loopback.

The browser bundle lives in ``web/workbench`` and its client expects the app at
``/faraday/``, assets under ``/faraday/assets/``, and its API at
``/admin/api/faraday/<path>``. Production serves that shape from the separate
Example Shop Node host, which meant a clone of this repository could open the
page but never the app. This module serves the same shape from this checkout so
``faraday dashboard`` does not depend on another repository.

The owner boundary follows the control socket's reasoning:

* it binds ``127.0.0.1`` only, on an ephemeral port;
* a random per-launch capability in the URL sets an ``HttpOnly``,
  ``SameSite=Strict`` cookie, and every request without it is refused;
* the ``Host`` header must name the loopback address we bound, which stops a
  DNS-rebinding page from driving it;
* the launch capability is single use: the first grant consumes it;
* ``SameSite`` ignores ports, so a page on another ``127.0.0.1`` port is
  same-site and its POST carries the cookie. Every request that is not GET or
  HEAD must therefore come from this origin (``Origin`` equal to ours, or
  ``Sec-Fetch-Site: same-origin``), and a proxied body must be JSON;
* the control socket's bearer token is added server-side and never reaches the
  page or the URL;
* static paths are resolved and must stay under ``web/workbench``, and only
  known web extensions are served;
* a request body is bounded, and only ``/v1`` API paths are proxied;
* the App's own settings are kept by the host in the Faraday home
  (``ui-state-snapshot.js`` to read, ``PUT ui-state`` to change), because the browser's
  storage is keyed by origin and the port, so the origin, changes every launch.
"""

from __future__ import annotations

import http.client
import json
import re
import secrets
import socket
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

from .. import connectors as connectors_mod
from .. import paths, sockpath
from .. import resources as _resources
from . import ui_state
from .uploads import body_limit
from ..app_launcher import APP_PATH

try:
    APP_ROOT = _resources.asset_dir("web/workbench")
except FileNotFoundError:
    APP_ROOT = Path(__file__).resolve().parents[2] / "web" / "workbench"
API_PREFIX = "/admin/api/faraday"
UPSTREAM_PREFIX = "/v1"
APP_PREFIX = "/faraday"
COOKIE_NAME = "faraday_workbench"
UI_STATE_SCRIPT = APP_PREFIX + "/ui-state-snapshot.js"
UI_STATE_ROUTE = APP_PREFIX + "/ui-state"
MAX_BODY = 1 << 20
# The control service sends a keepalive on an idle run stream every 10 s.
STREAM_IDLE_TIMEOUT = 35.0
# A refused request's unread body is read and dropped (at most this much, this long) before the close.
DRAIN_LIMIT = 1 << 16
DRAIN_TIMEOUT = 0.5

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
    ".png": "image/png",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}

_OWNER_ONLY_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>Open Faraday from its link</title>
  <style>
    :root {
      color-scheme: light dark;
      --bg: #f6f8fb;
      --card: #ffffff;
      --line: #d6dde8;
      --text: #111827;
      --code-bg: #eef2f7;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #070b16;
        --card: #0b132b;
        --line: #24405f;
        --text: #f1f7ff;
        --code-bg: #070b16;
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      display: grid;
      place-items: center;
      padding: 20px;
      background: var(--bg);
      color: var(--text);
      font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
      line-height: 1.5;
    }
    main {
      width: min(100%, 460px);
      padding: 24px;
      border: 1px solid var(--line);
      border-radius: 12px;
      background: var(--card);
    }
    h1 { margin: 0 0 12px; font-size: 1.25rem; line-height: 1.3; }
    p { margin: 0 0 12px; }
    pre {
      margin: 0;
      padding: 12px 14px;
      overflow-x: auto;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--code-bg);
      font: 0.9375rem/1.4 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }
  </style>
</head>
<body>
  <main>
    <h1>Open Faraday from its link</h1>
    <p>This page belongs to the person who runs Faraday on this computer. For their safety it opens only from a fresh link.</p>
    <p>Run this in a terminal to get one:</p>
    <pre>faraday app</pre>
  </main>
</body>
</html>
""".encode("utf-8")


class HostError(Exception):
    """The host cannot start. The message is safe to show the owner."""


def upstream_timeout(route: str) -> float:
    """Turning an add-on on may download it first, and git may have a large project to copy; the rest answers soon."""
    path = route.split("?", 1)[0]
    if path in {"/v1/connectors/enable", "/v1/addons/setup/test"}:
        return connectors_mod.FIRST_START_S + 30.0
    if path == "/v1/workbench/runs" or re.fullmatch(r"/v1/workbench/runs/[^/]+/copy(?:/bring|/drop)?", path):
        return 180.0
    if re.fullmatch(r"/v1/workbench/runs/[^/]+/copy/review", path):
        return 900.0
    if path == "/v1/addons/directories/refresh":
        return 180.0
    if path == "/v1/addons/directories/fetch":
        return 270.0
    return 60.0 if path == "/v1/addons/tools" else 30.0


class _UnixConnection(http.client.HTTPConnection):
    """An HTTP client that speaks to the control service over its Unix socket."""

    def __init__(self, path: str | Path, timeout: float = 30.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self.unix_path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address,
        handler,
        *,
        app_root: Path,
        socket_path: Path,
        token: str,
        session: str,
        nonce: str,
        token_getter: Callable[[], str | None] | None = None,
        ui_state_path: Path | None = None,
    ) -> None:
        super().__init__(address, handler)
        self.ui_state_path = ui_state_path
        self.app_root = Path(app_root).resolve()
        self.socket_path = Path(socket_path)
        self.token = token
        self.token_getter = token_getter
        self.session = session
        self.nonce = nonce
        self.nonce_lock = threading.Lock()


class _Handler(BaseHTTPRequestHandler):
    server_version = "FaradayWorkbenchHost"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # Never print the request line: the launch URL carries a capability.
    def log_message(self, fmt: str, *args) -> None:
        return

    def finish(self) -> None:
        """Send the reply, then drop what the client is still sending before the socket closes.

        Closing with unread data sends a reset, and macOS then discards the reply the client
        has not read yet, so a refused POST showed "connection reset" instead of the 403.
        The bytes are read and dropped, never parsed as a request.
        """
        try:
            super().finish()
        finally:
            if self.close_connection:
                self._drain_before_close()

    def _drain_before_close(self) -> None:
        sock = self.connection
        try:
            sock.shutdown(socket.SHUT_WR)
            sock.settimeout(DRAIN_TIMEOUT)
            left = DRAIN_LIMIT
            while left > 0:
                chunk = sock.recv(min(8192, left))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    # -- responses ------------------------------------------------------
    def _send(self, status: int, body: bytes = b"", ctype: str = "application/json", headers=()) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"))

    def _refuse(self, status: int, reason: str) -> None:
        self._json(status, {"ok": False, "reason": reason})

    # -- owner gate -----------------------------------------------------
    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.server.server_address[1]
        return host in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _cookie(self) -> str:
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE_NAME:
                return value
        return ""

    def _authorized(self) -> bool:
        return secrets.compare_digest(self._cookie(), self.server.session)

    def _wants_html_page(self, method: str, route: str) -> bool:
        if method != "GET":
            return False
        if route == API_PREFIX or route.startswith(API_PREFIX + "/"):
            return False
        accept = (self.headers.get("Accept") or "").lower()
        if "text/html" not in accept:
            return False
        return (
            route == "/"
            or route == APP_PREFIX
            or route.startswith(APP_PREFIX + "/")
            or route.endswith(".html")
        )

    def _same_origin(self) -> bool:
        port = self.server.server_address[1]
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin:
            return origin in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        return (self.headers.get("Sec-Fetch-Site") or "").strip().lower() == "same-origin"

    def _consume_nonce(self, key: str) -> bool:
        with self.server.nonce_lock:
            nonce = self.server.nonce
            if not nonce or not secrets.compare_digest(key, nonce):
                return False
            # Single use: the URL lingers in history and terminal scrollback.
            self.server.nonce = ""
            return True

    def _grant_session(self, destination: str = APP_PREFIX + "/") -> None:
        self._send(
            302,
            b"",
            "text/plain; charset=utf-8",
            headers=[
                ("Location", destination),
                (
                    "Set-Cookie",
                    f"{COOKIE_NAME}={self.server.session}; Path=/; HttpOnly; SameSite=Strict",
                ),
            ],
        )

    # -- static bundle --------------------------------------------------
    def _static(self, relative: str) -> None:
        if not relative or relative.endswith("/"):
            return self._refuse(404, "not found")
        try:
            resolved = (self.server.app_root / relative).resolve(strict=True)
        except (OSError, RuntimeError):
            resolved = None
        if resolved is not None and resolved.is_relative_to(self.server.app_root) and resolved.is_file():
            ctype = STATIC_TYPES.get(resolved.suffix.lower())
            if ctype is not None:
                return self._send(200, resolved.read_bytes(), ctype)
        # Fallback: plugin web files under views/
        if relative.startswith("views/"):
            from .. import plugin_data
            plugin_path = plugin_data.web_file(relative)
            if plugin_path is not None:
                ctype = STATIC_TYPES.get(plugin_path.suffix.lower())
                if ctype is not None:
                    return self._send(200, plugin_path.read_bytes(), ctype)
        return self._refuse(404, "not found")

    # -- proxy ----------------------------------------------------------
    def _proxy(self, method: str, parsed) -> None:
        upstream = UPSTREAM_PREFIX + (parsed.path[len(API_PREFIX) :] or "/")
        if parsed.query:
            upstream += "?" + parsed.query
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._refuse(400, "bad Content-Length")
        if length < 0:
            self.close_connection = True
            return self._refuse(400, "bad Content-Length")
        if length > body_limit(upstream, MAX_BODY):
            return self._refuse(413, "request body too large")
        if length:
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self.close_connection = True
                return self._refuse(415, "request body must be application/json")
        body = self.rfile.read(length) if length else None
        token = self.server.token
        if not token and callable(getattr(self.server, "token_getter", None)):
            token = self.server.token_getter() or ""
            if token:
                self.server.token = token
        if not token:
            return self._refuse(
                502, "the control token is missing; run `faraday control` once to create it"
            )
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": self.headers.get("Accept") or "application/json",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection = _UnixConnection(self.server.socket_path, upstream_timeout(upstream))
        try:
            connection.request(method, upstream, body=body, headers=headers)
            # Held now: a `Connection: close` reply detaches it from `connection`.
            upstream_sock = connection.sock
            response = connection.getresponse()
        except OSError as exc:
            connection.close()
            return self._refuse(
                502,
                f"the control service is not answering ({type(exc).__name__}); "
                "start it with `faraday control`",
            )
        try:
            self.send_response(response.status)
            self.send_header("Content-Type", response.getheader("Content-Type") or "application/json")
            self.send_header("Cache-Control", "no-store")
            sized = response.getheader("Content-Length")
            if sized is not None:
                self.send_header("Content-Length", sized)
            else:
                # A streamed reply (SSE) has no length; close delimits it.
                self.send_header("Connection", "close")
                self.close_connection = True
                if upstream_sock is not None:
                    upstream_sock.settimeout(STREAM_IDLE_TIMEOUT)
            self.end_headers()
            if self.command != "HEAD":
                while True:
                    # read1: forward an SSE event as soon as it arrives.
                    chunk = response.read1(8192) if sized is None else response.read(8192)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except OSError:
            # The browser went away, or the control side stopped sending even
            # keepalives: end this hop quietly; the page reconnects.
            self.close_connection = True
        finally:
            connection.close()

    # -- the App's own settings ----------------------------------------
    def _save_ui_state(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length <= 0:
            self.close_connection = True
            return self._refuse(400, "send the changed settings as a JSON body")
        if length > ui_state.MAX_BODY:
            self.close_connection = True
            return self._refuse(413, "request body too large")
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self.close_connection = True
            return self._refuse(415, "request body must be application/json")
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeError, ValueError):
            return self._refuse(400, "the body is not JSON")
        changes = body.get("changes") if isinstance(body, dict) else None
        try:
            saved = ui_state.apply_changes(changes, self.server.ui_state_path)
        except ui_state.UiStateError as exc:
            return self._refuse(400, str(exc))
        except OSError as exc:
            return self._refuse(500, f"could not save the App's settings ({type(exc).__name__})")
        self._json(200, {"ok": True, "kept": len(saved["items"])})

    # -- routing --------------------------------------------------------
    def _handle(self, method: str) -> None:
        if not self._host_ok():
            return self._refuse(403, "refused: unexpected Host header")
        parsed = urlsplit(self.path)
        route = parsed.path or "/"
        if route == "/healthz":
            return self._json(
                200,
                {
                    "ok": True,
                    "host": "faraday-workbench",
                    "app_root": str(self.server.app_root),
                },
            )
        if method == "GET" and route in (
            APP_PREFIX,
            APP_PREFIX + "/",
            APP_PREFIX + "/" + APP_PATH,
            APP_PREFIX + "/live.html",
        ):
            key = parse_qs(parsed.query).get("k", [""])[0]
            if key and self._consume_nonce(key):
                base = (
                    route
                    if route in (APP_PREFIX + "/" + APP_PATH, APP_PREFIX + "/live.html")
                    else APP_PREFIX + "/"
                )
                extra = urlencode(
                    [
                        (name, value)
                        for name, value in parse_qsl(parsed.query, keep_blank_values=True)
                        if name != "k"
                    ],
                    doseq=True,
                )
                destination = f"{base}?{extra}" if extra else base
                return self._grant_session(destination)
        if not self._authorized():
            # The body is not read, so what follows on this connection would be taken as the next request.
            self.close_connection = True
            if self._wants_html_page(method, route):
                return self._send(403, _OWNER_ONLY_HTML, "text/html; charset=utf-8")
            return self._refuse(
                403,
                "this workbench host is owner-only; open the URL `faraday dashboard` printed",
            )
        if method not in ("GET", "HEAD") and not self._same_origin():
            self.close_connection = True
            return self._refuse(403, "refused: cross-origin request")
        if route == UI_STATE_ROUTE and method == "PUT":
            return self._save_ui_state()
        if method in ("GET", "HEAD"):
            if route in ("/", APP_PREFIX, APP_PREFIX + "/"):
                return self._static("index.html")
            if route == APP_PREFIX + "/app.html":
                return self._static("app.html")
            if route == APP_PREFIX + "/live.html":
                return self._static("live.html")
            if route == UI_STATE_SCRIPT:
                # SameSite ignores ports: a page on another 127.0.0.1 port would send the cookie
                # with a <script src> here and read the settings from the global it sets.
                site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
                if site in ("same-site", "cross-site"):
                    return self._refuse(403, "refused: the App's settings load only from the App")
                try:
                    script = ui_state.snapshot_script(self.server.ui_state_path)
                except OSError:
                    script = b"globalThis.__FARADAY_UI_STATE__ = null;\n"
                return self._send(200, script, STATIC_TYPES[".js"])
            if route == "/favicon.ico":
                return self._static("media/faraday-mark-32.png")
            if route == APP_PREFIX + "/" + APP_PATH:
                return self._static(APP_PATH)
            if route.startswith(APP_PREFIX + "/assets/"):
                return self._static(route[len(APP_PREFIX + "/assets/") :])
            if route.startswith(APP_PREFIX + "/plugin-tabs/"):
                # Plugin web tab static assets: /faraday/plugin-tabs/<tab_id>/<asset>
                parts = route[len(APP_PREFIX + "/plugin-tabs/") :].split("/", 1)
                if len(parts) == 2:
                    tab_id, asset = parts
                    from .. import plugin_data
                    resolved = plugin_data.web_tab_file(tab_id, asset)
                    if resolved is not None:
                        ctype = STATIC_TYPES.get(resolved.suffix.lower())
                        if ctype is not None:
                            return self._send(200, resolved.read_bytes(), ctype)
                return self._refuse(404, "not found")
        if route == API_PREFIX or route.startswith(API_PREFIX + "/"):
            return self._proxy(method, parsed)
        self._refuse(404, "not found")

    def do_GET(self) -> None:
        self._handle("GET")

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_PATCH(self) -> None:
        self._handle("PATCH")

    def do_DELETE(self) -> None:
        self._handle("DELETE")


class WorkbenchHost:
    """A loopback host for ``web/workbench`` plus the control API behind it."""

    def __init__(
        self,
        *,
        app_root: str | Path | None = None,
        socket_path: str | Path | None = None,
        token_path: str | Path | None = None,
        port: int = 0,
        ui_state_path: str | Path | None = None,
    ) -> None:
        self.app_root = Path(app_root) if app_root else APP_ROOT
        # None means the Faraday home's state directory, resolved on first use.
        self.ui_state_path = Path(ui_state_path) if ui_state_path else None
        self.socket_path = sockpath.fit(Path(socket_path)) if socket_path else paths.control_socket_path()
        self.token_path = Path(token_path) if token_path else paths.control_token_path()
        self.requested_port = int(port or 0)
        self.nonce = secrets.token_urlsafe(24)
        self.session = secrets.token_urlsafe(32)
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._server is None:
            return self.requested_port
        return int(self._server.server_address[1])

    def url(self, *, launch: bool = True) -> str:
        base = f"http://127.0.0.1:{self.port}{APP_PREFIX}/"
        return f"{base}?k={self.nonce}" if launch else base

    def control_ready(self) -> dict[str, bool]:
        return {"socket": self.socket_path.exists(), "token": self._token() is not None}

    def _token(self) -> str | None:
        try:
            value = self.token_path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return value or None

    def start(self) -> str:
        """Bind, serve in a background thread, and return the launch URL."""
        if not self.app_root.is_dir():
            raise HostError(f"the workbench web bundle is missing at {self.app_root}")
        try:
            server = _Server(
                ("127.0.0.1", self.requested_port),
                _Handler,
                app_root=self.app_root,
                socket_path=self.socket_path,
                token=self._token() or "",
                token_getter=self._token,
                session=self.session,
                nonce=self.nonce,
                ui_state_path=self.ui_state_path,
            )
        except OSError as exc:
            raise HostError(f"cannot bind 127.0.0.1:{self.requested_port} ({exc})") from exc
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever, name="faraday-workbench-host", daemon=True
        )
        self._thread.start()
        return self.url()

    def wait(self) -> None:
        """Block while the host serves. Interrupt with Ctrl+C."""
        if self._thread is not None:
            self._thread.join()

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


__all__ = ["APP_ROOT", "HostError", "WorkbenchHost"]

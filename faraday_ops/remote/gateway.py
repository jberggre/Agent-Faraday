"""Remote Control HTTP/SSE gateway with mandatory Tailscale TLS and cryptographic device auth."""

from __future__ import annotations

import contextlib
import hashlib
import json
import queue
import socket
import ssl
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any
from urllib.parse import urlsplit

from .crypto import require_cryptography
from .net import is_loopback_address, validate_bind_address
from .store import PairingError, RateLimiter, RemoteDeviceStore

CSP_HEADER = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
    "form-action 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)


# ---------------------------------------------------------------------------
# Bridge: narrow in-process interface
# ---------------------------------------------------------------------------

class RemoteBridge:
    """Narrow in-process bridge between the gateway and the host session layer."""

    def __init__(
        self,
        sessions: list[dict[str, Any]] | None = None,
        approvals: list[dict[str, Any]] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._sessions: list[dict[str, Any]] = list(sessions) if sessions else []
        self._approvals: list[dict[str, Any]] = list(approvals) if approvals else []

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(s) for s in self._sessions]

    def list_approvals(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(a) for a in self._approvals]

    def send_prompt(self, session_id: str, prompt: str, *, device_id: str) -> dict[str, Any]:
        with self._lock:
            target = next((s for s in self._sessions if s.get("id") == session_id), None)
            if target is None:
                return {"ok": False, "error": "unknown_session"}
            msgs = target.setdefault("messages", [])
            msgs.append({"role": "user", "text": prompt, "device_id": device_id, "at": datetime.now(UTC).isoformat()})
            return {"ok": True, "session_id": session_id, "prompt": prompt}

    def stop_run(self, session_id: str, *, device_id: str) -> dict[str, Any]:
        with self._lock:
            target = next((s for s in self._sessions if s.get("id") == session_id), None)
            if target is None:
                return {"ok": False, "error": "unknown_session"}
            target["status"] = "stopped"
            return {"ok": True, "session_id": session_id, "stopped": True}

    def decide_approval(
        self,
        card_id: str,
        decision: str,
        *,
        device_id: str = "",
        grant_standing: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            idx = next((i for i, a in enumerate(self._approvals) if a.get("card_id") == card_id), None)
            if idx is None:
                return {"ok": False, "error": "unknown_card"}
            card = self._approvals.pop(idx)
            return {
                "ok": True,
                "card_id": card_id,
                "decision": decision,
                "title": card.get("title", ""),
                "device_id": device_id,
            }


# ---------------------------------------------------------------------------
# Gateway
# ---------------------------------------------------------------------------

class RemoteGateway:
    """Dedicated HTTPS/SSE gateway for paired phones (TLS mandatory off loopback)."""

    STATIC_FILES = {
        "/": ("pair.html", "text/html; charset=utf-8"),
        "/pair": ("pair.html", "text/html; charset=utf-8"),
        "/app": ("pair.html", "text/html; charset=utf-8"),
        "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
        "/sw.js": ("sw.js", "application/javascript; charset=utf-8"),
        "/remote.js": ("remote.js", "application/javascript; charset=utf-8"),
        "/remote.css": ("remote.css", "text/css; charset=utf-8"),
        "/icon-192.png": ("icon-192.png", "image/png"),
        "/icon-512.png": ("icon-512.png", "image/png"),
        "/favicon.ico": ("icon-192.png", "image/png"),
    }
    DEFAULT_STATIC_DIR = Path(__file__).resolve().parents[2] / "web" / "workbench" / "remote"

    def __init__(
        self,
        store: RemoteDeviceStore,
        bridge: RemoteBridge,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        allow_loopback: bool = True,
        tls_cert: Path | str | None = None,
        tls_key: Path | str | None = None,
        allowed_hosts: list[str] | tuple[str, ...] = (),
        cfg: dict[str, Any] | None = None,
        static_dir: Path | None = None,
        heartbeat_s: float = 10.0,
        max_connections: int = 64,
        request_timeout_s: float = 10.0,
        push_sender: Any = None,
    ) -> None:
        require_cryptography()
        self.host = validate_bind_address(host, allow_loopback=allow_loopback)
        self._tls_cert = Path(tls_cert) if tls_cert else None
        self._tls_key = Path(tls_key) if tls_key else None

        # Mandatory TLS on any non-loopback address (plain HTTP refused off loopback!)
        if not is_loopback_address(self.host):
            if not self._tls_cert or not self._tls_key:
                raise ValueError(
                    "TLS certificate and key (from tailscale cert) are required for non-loopback addresses; plain HTTP is refused."
                )
            if not self._tls_cert.is_file() or not self._tls_key.is_file():
                raise ValueError("TLS certificate or key file does not exist.")
        elif (self._tls_cert is None) != (self._tls_key is None):
            raise ValueError("Both tls_cert and tls_key must be provided together.")

        self._scheme = "https" if (self._tls_cert and self._tls_key) else "http"

        remote_cfg = (cfg or {}).get("remote") or {}
        self._pair_limit = int(remote_cfg.get("pair_limit_per_10m", 5))
        self._send_limit = int(remote_cfg.get("send_limit_per_min", 30))
        self._approve_limit = int(remote_cfg.get("approve_limit_per_min", 10))
        self._global_rps = int(remote_cfg.get("global_rps", 20))
        self._max_body = int(remote_cfg.get("max_body_bytes", 16384))
        self._max_prompt = int(remote_cfg.get("max_prompt_chars", 8000))

        self.store = store
        self.bridge = bridge
        self.port = int(port)
        self.static_dir = Path(static_dir) if static_dir is not None else self.DEFAULT_STATIC_DIR
        self.heartbeat_s = max(0.05, float(heartbeat_s))
        self.request_timeout_s = max(1.0, float(request_timeout_s))
        self._conn_sem = threading.BoundedSemaphore(max(4, int(max_connections)))
        self._extra_allowed_hosts = [str(h).strip().lower() for h in allowed_hosts if str(h).strip()]
        self._allowed_hosts: set[str] = set()
        self._push_sender = push_sender
        self._closed = False
        self._lock = threading.Lock()
        self._streams: dict[str, queue.Queue[str | None]] = {}
        self._stream_stops: dict[str, threading.Event] = {}
        self._stream_kinds: dict[str, str] = {}
        self._proactive_log: list[dict[str, Any]] = []
        self._server: _ThreadingHTTPServer | None = None
        self._limiter = RateLimiter(global_rps=self._global_rps)
        self._bound_port: int = 0

    @property
    def scheme(self) -> str:
        return self._scheme

    @property
    def running(self) -> bool:
        return self._server is not None and not self._closed

    @property
    def url(self) -> str:
        if not self.running:
            return ""
        host_fmt = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self._scheme}://{host_fmt}:{self._bound_port}"

    def _rebuild_allowed_hosts(self, bound_port: int) -> None:
        host_fmt = f"[{self.host}]" if ":" in self.host else self.host
        allowed = {f"{host_fmt}:{bound_port}".lower(), host_fmt.lower()}
        if is_loopback_address(self.host):
            allowed.add(f"localhost:{bound_port}")
            allowed.add("localhost")
        for extra in self._extra_allowed_hosts:
            allowed.add(extra)
            if ":" not in extra:
                allowed.add(f"{extra}:{bound_port}")
        self._allowed_hosts = allowed

    def publish_event(
        self, event_type: str, payload: dict[str, Any], *, device_id: str | None = None
    ) -> None:
        data = json.dumps({"type": event_type, **payload}, separators=(",", ":"))
        is_approval = event_type.startswith("approval")
        with self._lock:
            if device_id is not None:
                if is_approval and self._stream_kinds.get(device_id) == "shared":
                    return
                q = self._streams.get(device_id)
                if q is not None:
                    q.put(data)
            else:
                for did, q in list(self._streams.items()):
                    if is_approval and self._stream_kinds.get(did) == "shared":
                        continue
                    q.put(data)

    def push_proactive_ping(self, payload: dict[str, Any]) -> int:
        """D6 hook: deliver a proactive ping to active SSE streams and non-revoked Web Push devices."""
        self._proactive_log.append(dict(payload))
        if len(self._proactive_log) > 100:
            self._proactive_log = self._proactive_log[-100:]
        count = 0
        data = json.dumps({"type": "ping", **payload}, separators=(",", ":"))
        with self._lock:
            for q in list(self._streams.values()):
                q.put(data)
                count += 1
        if self._push_sender is not None:
            for sub in self.store.list_push_subscriptions():
                with contextlib.suppress(Exception):
                    self._push_sender(sub, payload)
                    count += 1
        return count

    def _close_stream(self, device_id: str) -> None:
        with self._lock:
            stop = self._stream_stops.pop(device_id, None)
            q = self._streams.pop(device_id, None)
            self._stream_kinds.pop(device_id, None)
        if stop is not None:
            stop.set()
        if q is not None:
            q.put(None)

    def _close_all_streams(self) -> None:
        with self._lock:
            stops = list(self._stream_stops.values())
            queues = list(self._streams.values())
            self._stream_stops.clear()
            self._streams.clear()
            self._stream_kinds.clear()
        for stop in stops:
            stop.set()
        for q in queues:
            q.put(None)

    def revoke_device(self, device_id: str) -> bool:
        revoked = self.store.revoke_device(device_id)
        self._close_stream(device_id)
        return revoked

    def revoke_all(self) -> int:
        count = self.store.revoke_all()
        self._close_all_streams()
        return count

    def start(self) -> tuple[str, int]:
        self._closed = False
        server_cls = _ThreadingHTTPServerV6 if ":" in self.host else _ThreadingHTTPServer
        server = server_cls((self.host, self.port), _GatewayHandler)
        if self._tls_cert and self._tls_key:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(certfile=str(self._tls_cert), keyfile=str(self._tls_key))
            # Perform TLS handshake in worker thread under timeout + semaphore, NEVER on accept thread!
            server.socket = ctx.wrap_socket(
                server.socket,
                server_side=True,
                do_handshake_on_connect=False,
            )
        server.gateway = self
        server.daemon_threads = True
        server.timeout = 0.5
        self._server = server
        host, port = server.server_address[0], int(server.server_address[1])
        self._bound_port = port
        self._rebuild_allowed_hosts(port)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        return (host, port)

    def close(self) -> None:
        self._closed = True
        self._close_all_streams()
        server = self._server
        self._server = None
        if server is not None:
            server.shutdown()
            server.server_close()


# ---------------------------------------------------------------------------
# HTTP server & handler
# ---------------------------------------------------------------------------

class _ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    gateway: RemoteGateway


class _ThreadingHTTPServerV6(_ThreadingHTTPServer):
    address_family = socket.AF_INET6


class _GatewayHandler(BaseHTTPRequestHandler):
    """Fixed-allowlist handler for the remote-control gateway."""

    server_version = "Faraday"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def handle(self) -> None:
        gw = self._gw()
        if not gw._conn_sem.acquire(blocking=False):
            return
        try:
            self.connection.settimeout(gw.request_timeout_s)
            if isinstance(self.connection, ssl.SSLSocket):
                try:
                    self.connection.do_handshake()
                except (ssl.SSLError, TimeoutError, OSError):
                    return
            super().handle()
        except (TimeoutError, ssl.SSLError, OSError):
            pass
        finally:
            gw._conn_sem.release()

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def _gw(self) -> RemoteGateway:
        return self.server.gateway  # type: ignore[attr-defined]

    def _handle(self, method: str) -> None:
        gw = self._gw()
        if gw._closed:
            self._respond(503, {"ok": False, "error": "gateway_closed"})
            return

        # 1. Strict single Host header allowlist (blocks DNS rebinding & duplicate Host)
        host_headers = self.headers.get_all("Host") or []
        if len(host_headers) != 1:
            self._respond(403, {"ok": False, "error": "host_refused"})
            return
        host_header = host_headers[0].strip().lower()
        if not host_header or host_header not in gw._allowed_hosts:
            self._respond(403, {"ok": False, "error": "host_refused"})
            return

        # 2. Refuse ANY query string or matrix parameters (eliminates token-in-URL leaks)
        parsed = urlsplit(self.path)
        if parsed.query or ";" in parsed.path:
            self._respond(400, {"ok": False, "error": "query_strings_refused"})
            return

        # 3. Framing hardening: refuse Transfer-Encoding and duplicate Content-Length
        if self.headers.get("Transfer-Encoding") is not None:
            self._respond(400, {"ok": False, "error": "transfer_encoding_refused"})
            return
        cl_headers = self.headers.get_all("Content-Length") or []
        if len(cl_headers) > 1:
            self._respond(400, {"ok": False, "error": "duplicate_content_length"})
            return

        # 4. POST-specific checks: Content-Length cap + mandatory Origin & Sec-Fetch-Site
        if method == "POST":
            raw_len = cl_headers[0] if cl_headers else "0"
            try:
                content_length = int(raw_len)
            except ValueError:
                self._respond(400, {"ok": False, "error": "invalid_content_length"})
                return
            if content_length < 0:
                self._respond(400, {"ok": False, "error": "invalid_content_length"})
                return
            if content_length > gw._max_body:
                self._respond(413, {"ok": False, "error": "body_too_large"})
                return

            sec_fetch = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sec_fetch and sec_fetch != "same-origin":
                self._respond(403, {"ok": False, "error": "cross_site_refused"})
                return

            origin = self.headers.get("Origin")
            if not origin:
                self._respond(403, {"ok": False, "error": "origin_required"})
                return
            sp = urlsplit(origin)
            origin_scheme = sp.scheme.lower()
            origin_netloc = sp.netloc.lower()
            if (
                origin_scheme != gw._scheme
                or not origin_netloc
                or origin_netloc != host_header
                or sp.path
                or sp.query
                or sp.fragment
            ):
                self._respond(403, {"ok": False, "error": "origin_refused"})
                return

        # 5. Global rate limit (single count, never double-counted by per-route limiters)
        if not gw._limiter.allow_global():
            self._respond(429, {"ok": False, "error": "rate_limited"}, extra_headers={"Retry-After": "5"})
            return

        # 6. Fixed route table ONLY
        path = parsed.path.rstrip("/") or "/"
        if method == "GET" and path in gw.STATIC_FILES:
            self._serve_static(path)
            return

        routes = {
            ("POST", "/pair/start"): self._handle_pair_start,
            ("GET", "/pair/status"): self._handle_pair_status,
            ("GET", "/whoami"): self._handle_whoami,
            ("POST", "/auth/nonce"): self._handle_auth_nonce,
            ("GET", "/sessions"): self._handle_sessions,
            ("GET", "/events"): self._handle_events,
            ("POST", "/unlock"): self._handle_unlock,
            ("POST", "/send"): self._handle_send,
            ("POST", "/stop"): self._handle_stop,
            ("POST", "/approve"): self._handle_approve,
            ("POST", "/deny"): self._handle_deny,
            ("POST", "/logout"): self._handle_logout,
            ("POST", "/push/subscribe"): self._handle_push_subscribe,
        }
        fn = routes.get((method, path))
        if fn is None:
            self._respond(404, {"ok": False, "error": "not_found"})
            return
        fn()

    # ---- shared helpers --------------------------------------------------

    def _send_security_headers(
        self, *, no_store: bool = True, cache_control: str | None = None
    ) -> None:
        self.send_header("Content-Security-Policy", CSP_HEADER)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if self._gw().scheme == "https":
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        elif no_store:
            self.send_header("Cache-Control", "no-store")

    def _respond(
        self, code: int, body: dict[str, Any], extra_headers: dict[str, str] | None = None
    ) -> None:
        raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self._send_security_headers(no_store=True)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _read_raw_and_json(self) -> tuple[bytes, dict[str, Any]] | tuple[None, None]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return b"", {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return None, None
        if not isinstance(data, dict):
            return None, None
        return raw, data

    def _authenticate(self) -> dict[str, Any] | None:
        auth = self.headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            self._respond(401, {"ok": False, "error": "unauthorized"})
            return None
        token = auth[7:].strip()
        client_ip = self.client_address[0] if self.client_address else ""
        device = self._gw().store.verify_device_token(token, client_ip=client_ip)
        if device is None:
            self._respond(401, {"ok": False, "error": "unauthorized"})
            return None
        return device

    def _require_12h_unlock(self, device: dict[str, Any]) -> bool:
        gw = self._gw()
        did = device["device_id"]
        if not gw.store.unlock_valid(did, now=datetime.now(UTC)):
            ch = gw.store.issue_unlock_challenge(did)
            self._respond(403, {"ok": False, "error": "unlock_required", "challenge": ch})
            return False
        return True

    def _verify_signed_command(
        self, device: dict[str, Any], method: str, path: str, raw: bytes, body: dict[str, Any]
    ) -> bool:
        """Enforce monotonic counter + nonce replay check AND device-key ECDSA signature."""
        raw_counter = body.get("counter")
        if isinstance(raw_counter, bool) or raw_counter is None:
            self._respond(409, {"ok": False, "error": "replay_detected"})
            return False
        try:
            counter = int(raw_counter)
        except (TypeError, ValueError):
            self._respond(409, {"ok": False, "error": "replay_detected"})
            return False
        nonce = str(body.get("nonce") or "").strip()

        # Verify cryptographic device-key proof-of-possession BEFORE updating replay state
        sig_b64 = (self.headers.get("X-Device-Signature") or "").strip()
        body_hash = hashlib.sha256(raw).hexdigest()
        signed_msg = f"{method}:{path}:{counter}:{nonce}:{body_hash}".encode()
        if not self._gw().store.verify_command_signature(
            device["device_id"], message=signed_msg, signature_b64=sig_b64
        ):
            self._respond(401, {"ok": False, "error": "invalid_device_signature"})
            return False

        if not self._gw().store.check_replay(device["device_id"], counter=counter, nonce=nonce):
            self._respond(409, {"ok": False, "error": "replay_detected"})
            return False
        return True

    # ---- static allowlist ------------------------------------------------

    def _serve_static(self, path: str) -> None:
        gw = self._gw()
        entry = gw.STATIC_FILES.get(path)
        if not entry or not gw.static_dir.is_dir():
            self._respond(404, {"ok": False, "error": "not_found"})
            return
        filename, content_type = entry
        filepath = (gw.static_dir / filename).resolve()
        if not filepath.is_relative_to(gw.static_dir.resolve()) or not filepath.is_file():
            self._respond(404, {"ok": False, "error": "not_found"})
            return
        content = filepath.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self._send_security_headers(no_store=False, cache_control="no-cache")
        self.end_headers()
        self.wfile.write(content)

    # ---- pairing routes --------------------------------------------------

    def _handle_pair_start(self) -> None:
        gw = self._gw()
        src_ip = self.client_address[0] if self.client_address else "unknown"
        if not gw._limiter.allow(f"pair:{src_ip}", limit=gw._pair_limit, window_s=600.0):
            self._respond(429, {"ok": False, "error": "rate_limited"}, extra_headers={"Retry-After": "60"})
            return
        _raw, body = self._read_raw_and_json()
        if body is None:
            self._respond(400, {"ok": False, "error": "invalid_json"})
            return
        origin = (self.headers.get("Origin") or "").strip()
        try:
            result = gw.store.begin_phone_pairing(
                pairing_token=str(body.get("pairing_token") or ""),
                device_name=str(body.get("device_name") or ""),
                public_key=str(body.get("public_key") or ""),
                passkey_credential_id=str(body.get("passkey_credential_id") or ""),
                passkey_public_key=str(body.get("passkey_public_key") or ""),
                passkey_attestation_object=str(body.get("passkey_attestation_object") or ""),
                passkey_client_data_json=str(body.get("passkey_client_data_json") or ""),
                expected_origin=origin,
                require_registration_proof=True,
                client_ip=src_ip,
            )
        except PairingError as exc:
            msg = str(exc)
            code = 400 if any(w in msg.lower() for w in ("invalid", "expired", "no pending", "passkey", "registration")) else 403
            self._respond(code, {"ok": False, "error": msg})
            return
        self._respond(200, {
            "ok": True,
            "attempt_id": result["attempt_id"],
            "confirm_digits": result["confirm_digits"],
            "expires_at": result["expires_at"],
        })

    def _handle_pair_status(self) -> None:
        gw = self._gw()
        src_ip = self.client_address[0] if self.client_address else "unknown"
        if not gw._limiter.allow(f"pair_status:{src_ip}", limit=60, window_s=60.0):
            self._respond(429, {"ok": False, "error": "rate_limited"}, extra_headers={"Retry-After": "10"})
            return
        attempt_id = (self.headers.get("X-Pairing-Attempt") or "").strip()
        if not attempt_id:
            self._respond(400, {"ok": False, "error": "missing_attempt_header"})
            return

        # One-time pickup if host confirmed this exact attempt_id
        confirmed = gw.store.pop_confirmed_device(attempt_id)
        if confirmed is not None:
            self._respond(200, {
                "ok": True,
                "status": "confirmed",
                "device_id": confirmed["device_id"],
                "device_token": confirmed["device_token"],
            })
            return

        pp = gw.store.pending_pairing_summary()
        if pp is None or pp.get("used"):
            self._respond(200, {"ok": True, "status": "expired"})
            return
        now = datetime.now(UTC)
        if now > datetime.fromisoformat(pp["expires_at"]):
            self._respond(200, {"ok": True, "status": "expired"})
            return
        attempt = pp.get("attempt")
        if not attempt or attempt.get("attempt_id") != attempt_id:
            self._respond(200, {"ok": True, "status": "expired"})
            return
        if now > datetime.fromisoformat(attempt["expires_at"]):
            self._respond(200, {"ok": True, "status": "expired"})
            return
        self._respond(200, {"ok": True, "status": "pending"})

    # ---- authenticated routes --------------------------------------------

    def _handle_whoami(self) -> None:
        device = self._authenticate()
        if device is None:
            return
        gw = self._gw()
        if not gw._limiter.allow(f"whoami:{device['device_id']}", limit=60, window_s=60.0):
            self._respond(429, {"ok": False, "error": "rate_limited"}, extra_headers={"Retry-After": "10"})
            return
        unlock_ok = gw.store.unlock_valid(device["device_id"], now=datetime.now(UTC))
        self._respond(200, {"ok": True, "device": device, "unlock_valid": unlock_ok})

    def _handle_auth_nonce(self) -> None:
        device = self._authenticate()
        if device is None:
            return
        gw = self._gw()
        if not gw._limiter.allow(f"nonce:{device['device_id']}", limit=20, window_s=60.0):
            self._respond(429, {"ok": False, "error": "rate_limited"}, extra_headers={"Retry-After": "10"})
            return
        nonce_info = gw.store.issue_stream_nonce(device["device_id"])
        self._respond(200, {"ok": True, **nonce_info})

    def _handle_sessions(self) -> None:
        device = self._authenticate()
        if device is None or not self._require_12h_unlock(device):
            return
        gw = self._gw()
        device_id = device["device_id"]
        if not gw._limiter.allow(f"sessions:{device_id}", limit=30, window_s=60.0):
            self._respond(429, {"ok": False, "error": "rate_limited"}, extra_headers={"Retry-After": "10"})
            return
        # Proof-of-possession required so stolen bearer token alone cannot read transcripts/approvals
        nonce_id = (self.headers.get("X-Device-Nonce-Id") or "").strip()
        sig_b64 = (self.headers.get("X-Device-Signature") or "").strip()
        if not gw.store.verify_stream_signature(
            device_id, nonce_id=nonce_id, signature_b64=sig_b64, purpose="sessions"
        ):
            self._respond(401, {"ok": False, "error": "sessions_signature_required"})
            return
        approvals = [] if device.get("kind") == "shared" else gw.bridge.list_approvals()
        self._respond(200, {
            "ok": True,
            "sessions": gw.bridge.list_sessions(),
            "approvals": approvals,
        })

    def _handle_events(self) -> None:
        device = self._authenticate()
        if device is None or not self._require_12h_unlock(device):
            return
        gw = self._gw()
        device_id = device["device_id"]

        # Proof-of-possession: device MUST sign a single-use server nonce to open /events
        nonce_id = (self.headers.get("X-Device-Nonce-Id") or "").strip()
        sig_b64 = (self.headers.get("X-Device-Signature") or "").strip()
        if not gw.store.verify_stream_signature(device_id, nonce_id=nonce_id, signature_b64=sig_b64):
            self._respond(401, {"ok": False, "error": "stream_signature_required"})
            return

        # Max 1 active stream per device
        gw._close_stream(device_id)
        q: queue.Queue[str | None] = queue.Queue()
        stop_event = threading.Event()
        with gw._lock:
            gw._streams[device_id] = q
            gw._stream_stops[device_id] = stop_event
            gw._stream_kinds[device_id] = str(device.get("kind") or "personal")

        try:
            # Keep finite write timeout on SSE so a stalled TCP reader cannot hang revocation/shutdown
            self.connection.settimeout(gw.request_timeout_s)
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Connection", "close")
            self._send_security_headers(no_store=True)
            self.end_headers()

            def write_event(event_type: str, data: dict[str, Any]) -> bool:
                raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
                try:
                    self.wfile.write(f"event: {event_type}\ndata: ".encode())
                    self.wfile.write(raw)
                    self.wfile.write(b"\n\n")
                    self.wfile.flush()
                    return True
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return False

            approvals = [] if device.get("kind") == "shared" else gw.bridge.list_approvals()
            if not write_event("snapshot", {"sessions": gw.bridge.list_sessions(), "approvals": approvals}):
                return

            last_hb = time.monotonic()
            while not stop_event.is_set() and not gw._closed:
                try:
                    item = q.get(timeout=min(0.1, gw.heartbeat_s))
                except queue.Empty:
                    now_mono = time.monotonic()
                    if now_mono - last_hb >= gw.heartbeat_s:
                        # Re-check revocation, 30d/90d expiry, AND 12h unlock on every heartbeat
                        if not gw.store.device_is_active(device_id, now=datetime.now(UTC)):
                            break
                        if not write_event("heartbeat", {"at": datetime.now(UTC).isoformat()}):
                            break
                        last_hb = now_mono
                    continue

                if item is None:
                    break
                try:
                    ev = json.loads(item)
                    if not write_event(str(ev.get("type") or "message"), ev):
                        break
                except (json.JSONDecodeError, TypeError):
                    pass
        finally:
            with gw._lock:
                if gw._streams.get(device_id) is q:
                    gw._streams.pop(device_id, None)
                    gw._stream_stops.pop(device_id, None)
                    gw._stream_kinds.pop(device_id, None)

    def _handle_unlock(self) -> None:
        device = self._authenticate()
        if device is None:
            return
        gw = self._gw()
        if not gw._limiter.allow(f"unlock:{device['device_id']}", limit=10, window_s=60.0):
            self._respond(429, {"ok": False, "error": "rate_limited"}, extra_headers={"Retry-After": "10"})
            return
        _raw, body = self._read_raw_and_json()
        if body is None:
            self._respond(400, {"ok": False, "error": "invalid_json"})
            return
        if body.get("request_challenge"):
            ch = gw.store.issue_unlock_challenge(device["device_id"])
            self._respond(200, {"ok": True, "challenge": ch})
            return
        cid = str(body.get("challenge_id") or "").strip()
        assertion = body.get("assertion")
        if not cid or not assertion:
            self._respond(400, {"ok": False, "error": "missing_challenge_or_assertion"})
            return
        # Reject non-dict assertions (plain strings are no longer accepted)
        if not isinstance(assertion, dict):
            self._respond(403, {"ok": False, "error": "unlock_failed"})
            return
        origin = (self.headers.get("Origin") or "").strip()
        if gw.store.record_unlock(
            device["device_id"], challenge_id=cid, assertion=assertion, expected_origin=origin
        ):
            self._respond(200, {"ok": True, "unlocked": True})
        else:
            self._respond(403, {"ok": False, "error": "unlock_failed"})

    def _handle_send(self) -> None:
        device = self._authenticate()
        if device is None or not self._require_12h_unlock(device):
            return
        gw = self._gw()
        if not gw._limiter.allow(f"send:{device['device_id']}", limit=gw._send_limit, window_s=60.0):
            self._respond(429, {"ok": False, "error": "rate_limited"}, extra_headers={"Retry-After": "10"})
            return
        raw, body = self._read_raw_and_json()
        if raw is None or body is None:
            self._respond(400, {"ok": False, "error": "invalid_json"})
            return
        if not self._verify_signed_command(device, "POST", "/send", raw, body):
            return
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            self._respond(400, {"ok": False, "error": "empty_prompt"})
            return
        if len(prompt) > gw._max_prompt:
            self._respond(400, {"ok": False, "error": "prompt_too_long"})
            return
        session_id = str(body.get("session_id") or "").strip()
        result = gw.bridge.send_prompt(session_id, prompt, device_id=device["device_id"])
        if not result.get("ok"):
            self._respond(404, result)
            return
        gw.publish_event("message", result)
        self._respond(200, result)

    def _handle_stop(self) -> None:
        device = self._authenticate()
        if device is None or not self._require_12h_unlock(device):
            return
        gw = self._gw()
        if not gw._limiter.allow(f"stop:{device['device_id']}", limit=gw._send_limit, window_s=60.0):
            self._respond(429, {"ok": False, "error": "rate_limited"}, extra_headers={"Retry-After": "10"})
            return
        raw, body = self._read_raw_and_json()
        if raw is None or body is None:
            self._respond(400, {"ok": False, "error": "invalid_json"})
            return
        if not self._verify_signed_command(device, "POST", "/stop", raw, body):
            return
        session_id = str(body.get("session_id") or "").strip()
        result = gw.bridge.stop_run(session_id, device_id=device["device_id"])
        if not result.get("ok"):
            self._respond(404, result)
            return
        gw.publish_event("run.stopped", result)
        self._respond(200, result)

    def _handle_approve(self) -> None:
        device = self._authenticate()
        if device is None:
            return
        gw = self._gw()
        if not gw._limiter.allow(f"approve:{device['device_id']}", limit=gw._approve_limit, window_s=60.0):
            self._respond(429, {"ok": False, "error": "rate_limited"}, extra_headers={"Retry-After": "10"})
            return
        raw, body = self._read_raw_and_json()
        if raw is None or body is None:
            self._respond(400, {"ok": False, "error": "invalid_json"})
            return
        if not self._verify_signed_command(device, "POST", "/approve", raw, body):
            return
        if device.get("kind") == "shared":
            self._respond(403, {"ok": False, "error": "shared_device_cannot_approve"})
            return
        cid = str(body.get("unlock_challenge_id") or "").strip()
        assertion = body.get("unlock_assertion")
        # Reject non-dict assertions (plain strings are no longer accepted)
        if not isinstance(assertion, dict):
            ch = gw.store.issue_unlock_challenge(device["device_id"])
            self._respond(403, {"ok": False, "error": "approval_unlock_required", "challenge": ch})
            return
        origin = (self.headers.get("Origin") or "").strip()
        if not cid or not assertion or not gw.store.unlock_valid(
            device["device_id"],
            require_fresh_for_approval=True,
            approval_challenge_id=cid,
            approval_assertion=assertion,
            expected_origin=origin,
        ):
            ch = gw.store.issue_unlock_challenge(device["device_id"])
            self._respond(403, {"ok": False, "error": "approval_unlock_required", "challenge": ch})
            return
        card_id = str(body.get("card_id") or "").strip()
        result = gw.bridge.decide_approval(
            card_id, "approve", device_id=device["device_id"], grant_standing=bool(body.get("grant_standing", False))
        )
        if not result.get("ok"):
            self._respond(404, result)
            return
        gw.publish_event("approval.decided", result)
        self._respond(200, result)

    def _handle_deny(self) -> None:
        device = self._authenticate()
        if device is None or not self._require_12h_unlock(device):
            return
        gw = self._gw()
        if not gw._limiter.allow(f"deny:{device['device_id']}", limit=gw._approve_limit, window_s=60.0):
            self._respond(429, {"ok": False, "error": "rate_limited"}, extra_headers={"Retry-After": "10"})
            return
        raw, body = self._read_raw_and_json()
        if raw is None or body is None:
            self._respond(400, {"ok": False, "error": "invalid_json"})
            return
        if not self._verify_signed_command(device, "POST", "/deny", raw, body):
            return
        if device.get("kind") == "shared":
            self._respond(403, {"ok": False, "error": "shared_device_cannot_decide"})
            return
        card_id = str(body.get("card_id") or "").strip()
        result = gw.bridge.decide_approval(card_id, "deny", device_id=device["device_id"])
        if not result.get("ok"):
            self._respond(404, result)
            return
        gw.publish_event("approval.decided", result)
        self._respond(200, result)

    def _handle_logout(self) -> None:
        device = self._authenticate()
        if device is None:
            return
        gw = self._gw()
        raw, body = self._read_raw_and_json()
        if raw is None or body is None:
            self._respond(400, {"ok": False, "error": "invalid_json"})
            return
        if not self._verify_signed_command(device, "POST", "/logout", raw, body):
            return
        gw.revoke_device(device["device_id"])
        self._respond(200, {"ok": True, "logged_out": True})

    def _handle_push_subscribe(self) -> None:
        device = self._authenticate()
        if device is None or not self._require_12h_unlock(device):
            return
        gw = self._gw()
        if not gw._limiter.allow(f"push:{device['device_id']}", limit=10, window_s=60.0):
            self._respond(429, {"ok": False, "error": "rate_limited"}, extra_headers={"Retry-After": "10"})
            return
        raw, body = self._read_raw_and_json()
        if raw is None or body is None:
            self._respond(400, {"ok": False, "error": "invalid_json"})
            return
        if not self._verify_signed_command(device, "POST", "/push/subscribe", raw, body):
            return
        sub = body.get("subscription") if isinstance(body.get("subscription"), dict) else body
        try:
            gw.store.save_push_subscription(device["device_id"], sub)
        except ValueError as exc:
            self._respond(400, {"ok": False, "error": str(exc)})
            return
        self._respond(200, {"ok": True})

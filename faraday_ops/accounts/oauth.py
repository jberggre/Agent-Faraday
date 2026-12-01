"""Small bounded HTTP helpers and owner-host address policy."""

from __future__ import annotations

import http.client
import ipaddress
import json
import queue
import socket
import ssl
import threading
import time
import urllib.parse
from typing import Any

MAX_BODY = 2 * 1024 * 1024
_budget = threading.local()


class NetworkError(RuntimeError):
    """A safe network-policy or request error."""


def set_account_deadline(seconds: float) -> None:
    _budget.deadline = time.monotonic() + seconds


def remaining_timeout(maximum: float = 10.0) -> float:
    deadline = getattr(_budget, "deadline", None)
    if deadline is None:
        return maximum
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise NetworkError("Account read took too long.")
    return min(maximum, remaining)


def _resolve(host: str, port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
    try:
        values = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise NetworkError("Host could not be resolved.") from None
    result = tuple(dict.fromkeys(ipaddress.ip_address(row[4][0]) for row in values))
    if not result:
        raise NetworkError("Host did not resolve.")
    return result


def _resolve_bounded(
    host: str, port: int, timeout: float
) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
    result: queue.Queue[
        tuple[bool, tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...] | None]
    ] = queue.Queue(maxsize=1)

    def lookup() -> None:
        try:
            result.put((True, _resolve(host, port)))
        except (NetworkError, ValueError):
            result.put((False, None))

    threading.Thread(target=lookup, daemon=True).start()
    try:
        ok, value = result.get(timeout=timeout)
    except queue.Empty:
        raise NetworkError("Host resolution took too long.") from None
    if not ok or value is None:
        raise NetworkError("Host could not be resolved.")
    return value


def resolve_public_host(
    host: str, port: int, *, allow_local: bool = False, timeout: float = 10.0
) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
    addresses = _resolve_bounded(host, port, remaining_timeout(timeout))
    def rejected(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
        normalized = address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) else None
        checked = normalized or address
        return (
            address.is_loopback
            or address.is_private
            or address.is_link_local
            or address.is_multicast
            or address.is_reserved
            or address.is_unspecified
            or not checked.is_global
        )

    if not allow_local and any(rejected(address) for address in addresses):
        raise NetworkError("Host resolves to a non-public network address.")
    return addresses


def request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 10.0,
    allow_local: bool = False,
    max_body: int = MAX_BODY,
    allow_post: bool = False,
) -> tuple[int, dict[str, str], bytes]:
    timeout = remaining_timeout(timeout)
    operation_deadline = time.monotonic() + timeout
    if not isinstance(url, str) or any(
        ord(char) < 32 or 127 <= ord(char) < 160 for char in url
    ):
        raise NetworkError("Owner-provided service URL is invalid.")
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port or 443
    except ValueError:
        raise NetworkError("Owner-provided service URL is invalid.") from None
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise NetworkError("Owner-provided service URLs must use HTTPS.")
    if not 1 <= port <= 65535:
        raise NetworkError("Owner-provided service URL is invalid.")
    if method not in {"GET", "PROPFIND", "REPORT"} and not (
        method == "POST" and allow_post
    ):
        raise NetworkError("HTTP method is not allowed.")
    addresses = resolve_public_host(
        parsed.hostname,
        port,
        allow_local=allow_local,
        timeout=max(0.001, operation_deadline - time.monotonic()),
    )
    path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    last_error: OSError | None = None
    for address in addresses:
        raw: socket.socket | None = None
        try:
            remaining = operation_deadline - time.monotonic()
            if remaining <= 0:
                raise NetworkError("Service operation took too long.")
            remaining = min(remaining, remaining_timeout())
            raw = socket.create_connection((str(address), port), timeout=remaining)
            raw.settimeout(min(operation_deadline - time.monotonic(), remaining_timeout()))
            if parsed.scheme == "https":
                context = ssl.create_default_context()
                raw = context.wrap_socket(raw, server_hostname=parsed.hostname)
            remaining = min(operation_deadline - time.monotonic(), remaining_timeout())
            if remaining <= 0:
                raise NetworkError("Service operation took too long.")
            connection = http.client.HTTPConnection(parsed.hostname, port, timeout=remaining)
            connection.sock = raw
            connection.request(method, path, body=body, headers=headers or {})
            raw.settimeout(min(operation_deadline - time.monotonic(), remaining_timeout()))
            response = connection.getresponse()
            payload = response.read(max_body + 1)
            if len(payload) > max_body:
                raise NetworkError("Service response exceeded the size limit.")
            if 300 <= response.status < 400:
                raise NetworkError("Service redirects are not allowed.")
            return response.status, {key.lower(): value for key, value in response.getheaders()}, payload
        except NetworkError:
            raise
        except (OSError, http.client.HTTPException, ssl.SSLError):
            last_error = OSError()
        finally:
            if raw is not None:
                try:
                    raw.close()
                except OSError:
                    pass
    raise NetworkError("Service could not be reached.") from last_error


def json_request(url: str, *, token: str, allow_local: bool = False) -> dict[str, Any]:
    status, _, body = request(
        url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        allow_local=allow_local,
    )
    if status < 200 or status >= 300:
        raise NetworkError(f"Service returned HTTP {status}.")
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise NetworkError("Service returned unreadable data.") from None
    if not isinstance(value, dict):
        raise NetworkError("Service returned unreadable data.")
    return value

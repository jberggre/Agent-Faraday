"""Read-only, TLS-protected IMAP metadata access."""

from __future__ import annotations

from datetime import datetime
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
import hashlib
import re
import socket
import ssl
import time
from typing import Any

from . import oauth, store
from .google import _clean, _decoded_header

PRESETS = {
    "fastmail": ("imap.fastmail.com", 993, False),
    "icloud": ("imap.mail.me.com", 993, False),
    "yahoo": ("imap.mail.yahoo.com", 993, False),
    "zoho": ("imap.zoho.com", 993, False),
    "aol": ("imap.aol.com", 993, False),
    "gmx": ("imap.gmx.com", 993, False),
    "proton-bridge": ("127.0.0.1", 1143, True),
}
MAX_LINE = 16_384
MAX_LITERAL = 65_536
MAX_TOTAL = 262_144


def validate_credential(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or any(ord(char) < 32 or 127 <= ord(char) < 160 for char in value)
    ):
        raise ValueError("IMAP credential is invalid.")
    return value


class _IMAP:
    def __init__(
        self,
        host: str,
        port: int,
        *,
        allow_local: bool,
        fingerprint: str = "",
    ):
        validate_credential(host)
        if not host or port not in range(1, 65536):
            raise oauth.NetworkError("IMAP server address is invalid.")
        self.connect_deadline = time.monotonic() + oauth.remaining_timeout(10)
        addresses = oauth.resolve_public_host(
            host,
            port,
            allow_local=allow_local,
            timeout=max(0.001, self.connect_deadline - time.monotonic()),
        )
        if fingerprint and any(
            not (
                address.is_loopback
                or getattr(address, "ipv4_mapped", None) is not None
                and address.ipv4_mapped.is_loopback
            )
            for address in addresses
        ):
            raise oauth.NetworkError("Certificate pinning is only allowed for a loopback bridge.")
        address = addresses[0]
        timeout = self._timeout()
        try:
            sock = socket.create_connection((str(address), port), timeout=timeout)
        except OSError:
            raise oauth.NetworkError("IMAP server could not be reached.") from None
        sock.settimeout(timeout)
        self.host = host
        self.sock: socket.socket = sock
        self.stream = sock.makefile("rb")
        self.count = 0
        self.tag = 0
        if port == 993:
            self._tls(fingerprint)
            self.connect_deadline = None
            self._read_until(None)
        else:
            self.connect_deadline = None
            self._read_until(None)
            self.command("STARTTLS")
            self._tls(fingerprint)

    def _tls(self, fingerprint: str) -> None:
        context = ssl.create_default_context()
        if fingerprint:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        try:
            self.sock.settimeout(self._timeout())
            self.stream.close()
            self.sock = context.wrap_socket(self.sock, server_hostname=self.host)
            if fingerprint:
                actual = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
                if actual.lower() != fingerprint.replace(":", "").lower():
                    raise oauth.NetworkError("IMAP certificate fingerprint did not match.")
            self.stream = self.sock.makefile("rb")
        except oauth.NetworkError:
            try:
                self.sock.close()
            except OSError:
                pass
            raise
        except (OSError, ssl.SSLError):
            try:
                self.sock.close()
            except OSError:
                pass
            raise oauth.NetworkError("IMAP TLS connection failed.") from None

    def _line(self) -> bytes:
        self.sock.settimeout(self._timeout())
        try:
            line = self.stream.readline(MAX_LINE + 1)
        except OSError:
            raise oauth.NetworkError("IMAP server stopped answering.") from None
        self.count += len(line)
        if not line or len(line) > MAX_LINE or self.count > MAX_TOTAL:
            raise oauth.NetworkError("IMAP response exceeded the size limit.")
        return line.rstrip(b"\r\n")

    def _read_until(self, tag: bytes | None) -> list[bytes]:
        lines: list[bytes] = []
        while True:
            line = self._line()
            lines.append(line)
            match = re.search(rb"\{(\d+)\}$", line)
            if match:
                size = int(match[1])
                if size > MAX_LITERAL or self.count + size > MAX_TOTAL:
                    raise oauth.NetworkError("IMAP response exceeded the size limit.")
                try:
                    literal = self.stream.read(size)
                except OSError:
                    raise oauth.NetworkError("IMAP server stopped answering.") from None
                self.count += len(literal)
                if len(literal) != size:
                    raise oauth.NetworkError("IMAP response ended unexpectedly.")
                lines.append(literal)
                continue
            if tag is None:
                if line.upper().startswith(b"* OK"):
                    return lines
                continue
            if line.startswith(tag + b" "):
                if not line.upper().startswith(tag + b" OK"):
                    raise oauth.NetworkError("IMAP server rejected a read request.")
                return lines

    def command(self, command: str) -> list[bytes]:
        self.tag += 1
        tag = f"A{self.tag:04d}".encode()
        try:
            self.sock.settimeout(self._timeout())
            self.sock.sendall(tag + b" " + command.encode("ascii") + b"\r\n")
        except (UnicodeError, OSError):
            raise oauth.NetworkError("IMAP request could not be sent.") from None
        return self._read_until(tag)

    def _timeout(self) -> float:
        timeout = oauth.remaining_timeout(10)
        if self.connect_deadline is not None:
            remaining = self.connect_deadline - time.monotonic()
            if remaining <= 0:
                raise oauth.NetworkError("IMAP connection took too long.")
            timeout = min(timeout, remaining)
        return timeout

    def authenticate(self, user: str, password: str) -> None:
        validate_credential(user)
        validate_credential(password)
        def quote(value: str) -> str:
            return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

        self.command(f"LOGIN {quote(user)} {quote(password)}")

    def unread(self) -> list[dict[str, str]]:
        self.command("EXAMINE INBOX")
        search = self.command("UID SEARCH UNSEEN")
        numbers = []
        for line in search:
            if line.upper().startswith(b"* SEARCH"):
                numbers = re.findall(rb"\d+", line[8:])
        headers: list[dict[str, str]] = []
        for uid in reversed(numbers[-8:]):
            response = self.command(
                f"UID FETCH {uid.decode('ascii')} (BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])"
            )
            for value in response:
                if value.startswith(b"* ") and b"FETCH" in value and value.endswith(b"}"):
                    continue
                if b"\n" in value or value.startswith(b"From:") or value.startswith(b"Subject:"):
                    message = BytesParser(policy=policy.compat32).parsebytes(value)
                    # Split first, decode after: a decoded name could pose as the address.
                    sender_name, sender_address = parseaddr(str(message.get("From", ""))[:1000])
                    headers.append({
                        "from_name": _decoded_header(sender_name, 200),
                        "from_address": _clean(sender_address, 200),
                        "subject": _decoded_header(str(message.get("Subject", "")), 200),
                        "date": _decoded_header(str(message.get("Date", "")), 100),
                    })
        return headers[:8]

    def close(self) -> None:
        try:
            self.stream.close()
            self.sock.close()
        except OSError:
            pass


def read_mail(
    host: str,
    port: int,
    user: str,
    password: str,
    *,
    allow_local: bool = False,
    fingerprint: str = "",
) -> list[dict[str, str]]:
    validate_credential(user)
    validate_credential(password)
    if fingerprint and not allow_local:
        raise oauth.NetworkError("Certificate pinning is only allowed for a loopback bridge.")
    client = _IMAP(host, port, allow_local=allow_local, fingerprint=fingerprint)
    try:
        client.authenticate(user, password)
        return client.unread()
    finally:
        client.close()


def brief_account(account: dict[str, Any], _now: datetime) -> dict[str, Any]:
    secret = store.get_secret(account["id"])
    items = read_mail(
        str(secret["host"]),
        int(secret["port"]),
        str(secret["user"]),
        str(secret["password"]),
        allow_local=bool(secret.get("allow_local")),
        fingerprint=str(secret.get("fingerprint", "")),
    )
    return {
        "ok": True,
        "calendar": {"ok": True, "items": [], "error": ""},
        "tasks": {"ok": True, "items": [], "error": ""},
        "mail": {"ok": True, "items": items, "error": ""},
    }


def preset(name: str) -> tuple[str, int, bool]:
    try:
        return PRESETS[name]
    except KeyError:
        raise ValueError("Unknown IMAP preset.") from None

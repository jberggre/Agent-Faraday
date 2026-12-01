"""SMTP transport using implicit TLS or verified STARTTLS only."""

from __future__ import annotations

import getpass
import ipaddress
import json
import os
import smtplib
import socket
import ssl
import stat
import uuid
from datetime import UTC, datetime
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime
from pathlib import Path
from typing import Any

from .outbox import Draft, SendResult, ascii_address

LOCAL_HOSTNAME = "faraday.invalid"


class _PinnedSMTP(smtplib.SMTP):
    def __init__(self, host: str, port: int, address: str, **kwargs: Any) -> None:
        self._pinned_address = address
        super().__init__(host, port, **kwargs)

    def _get_socket(self, host: str, port: int, timeout: float):
        del host
        return socket.create_connection((self._pinned_address, port), timeout)


class _PinnedSMTPSSL(smtplib.SMTP_SSL):
    def __init__(
        self, host: str, port: int, address: str, *, context: ssl.SSLContext, **kwargs: Any
    ) -> None:
        self._pinned_address = address
        super().__init__(host, port, context=context, **kwargs)

    def _get_socket(self, host: str, port: int, timeout: float):
        raw = socket.create_connection((self._pinned_address, port), timeout)
        return self.context.wrap_socket(raw, server_hostname=host)


class SMTPTransport:
    name = "smtp"

    def __init__(
        self,
        account: str,
        config: dict[str, Any],
        *,
        secret_path: str | os.PathLike[str],
        can_send: bool = True,
        can_draft: bool = False,
        allow_local: bool = False,
        timeout: float = 20.0,
    ) -> None:
        self.account = account
        self.config = dict(config)
        self.secret_path = Path(secret_path)
        self.can_send = bool(can_send)
        self.can_draft = bool(can_draft)
        self.allow_local = bool(allow_local)
        self.timeout = max(1.0, float(timeout))
        self._password: str | None = None

    def set_password(self, password: str) -> None:
        if not isinstance(password, str) or not password:
            raise ValueError("password is required")
        self.secret_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.secret_path.parent.chmod(0o700)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.secret_path, flags, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"password": password}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(self.secret_path, 0o600)
        self._password = password

    def _load_password(self) -> str:
        if self._password is not None:
            return self._password
        try:
            mode = self.secret_path.lstat().st_mode
            if not stat.S_ISREG(mode) or mode & 0o777 != 0o600:
                raise ValueError("SMTP password file must have mode 0600")
            value = json.loads(self.secret_path.read_text(encoding="utf-8"))
            password = value.get("password")
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError(f"cannot read SMTP password file: {exc}") from exc
        if not isinstance(password, str) or not password:
            raise ValueError("SMTP password file has no password")
        return password

    def _resolve(self, host: str, port: int) -> str:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not records:
            raise ValueError("SMTP host did not resolve")
        addresses: list[str] = []
        for record in records:
            address = str(record[4][0])
            if address not in addresses:
                addresses.append(address)
        for address in addresses:
            parsed = ipaddress.ip_address(address)
            if not self.allow_local and not parsed.is_global:
                raise ValueError("SMTP host must resolve only to public addresses")
        return addresses[0]

    @staticmethod
    def _message(draft: Draft) -> EmailMessage:
        message = EmailMessage(policy=SMTP)
        message["From"] = ascii_address(draft.from_address)
        if draft.to:
            message["To"] = ", ".join(map(ascii_address, draft.to))
        if draft.cc:
            message["Cc"] = ", ".join(map(ascii_address, draft.cc))
        message["Subject"] = draft.subject
        if draft.in_reply_to:
            message["In-Reply-To"] = draft.in_reply_to
        if draft.references:
            message["References"] = draft.references
        message["Message-ID"] = f"<{uuid.uuid4().hex}@{LOCAL_HOSTNAME}>"
        message["Date"] = format_datetime(datetime.now(UTC))
        message.set_content(draft.body)
        return message

    def _connect(self, host: str, port: int, address: str, context: ssl.SSLContext):
        kwargs = {"timeout": self.timeout, "local_hostname": LOCAL_HOSTNAME}
        if port == 465:
            server = _PinnedSMTPSSL(host, port, address, context=context, **kwargs)
            server.ehlo()
            return server
        server = _PinnedSMTP(host, port, address, **kwargs)
        server.ehlo()
        server.starttls(context=context)
        server.ehlo()
        return server

    def send(self, draft: Draft) -> SendResult:
        if not self.can_send:
            return SendResult(False, message="sending is not enabled for this account")
        try:
            message = self._message(draft)
        except Exception as exc:  # noqa: BLE001 - malformed message construction must be reported
            return SendResult(False, certain=True, message=f"{type(exc).__name__}: {exc}")
        host = str(self.config.get("host") or "").strip()
        port = self.config.get("port")
        if not host or port not in {465, 587}:
            return SendResult(False, message="SMTP requires TLS on port 465 or 587")
        try:
            address = self._resolve(host, int(port))
            password = self._load_password()
            context = ssl.create_default_context()
            server = self._connect(host, int(port), address, context)
        except Exception as exc:  # noqa: BLE001 - connection setup errors happen before acceptance
            return SendResult(False, certain=True, message=f"{type(exc).__name__}: {exc}")

        recipients = tuple(
            ascii_address(address) for field in ("to", "cc", "bcc") for address in getattr(draft, field)
        )
        data_started = False
        try:
            username = str(self.config.get("username") or draft.from_address)
            server.login(username, password)
            code, response = server.mail(ascii_address(draft.from_address))
            if code >= 400:
                server.rset()
                return SendResult(False, certain=True, message=f"SMTP MAIL refused: {response!r}")
            refused = []
            for recipient in recipients:
                code, response = server.rcpt(recipient)
                if code >= 400:
                    refused.append(recipient)
            if refused:
                server.rset()
                return SendResult(
                    False,
                    certain=True,
                    message=f"SMTP refused recipients before message data: {', '.join(refused)}",
                )
            try:
                data_started = True
                code, response = server.data(message.as_bytes(policy=SMTP))
            except smtplib.SMTPDataError as exc:
                return SendResult(False, certain=True, message=f"SMTP DATA refused: {exc}")
            if code >= 400:
                return SendResult(False, certain=True, message=f"SMTP DATA refused: {response!r}")
            if code != 250:
                return SendResult(False, certain=False, message=f"SMTP gave an unexpected answer: {code}")
            return SendResult(True, message_id=str(message["Message-ID"]), message="accepted")
        except Exception as exc:  # noqa: BLE001 - exceptions during DATA may mean it was accepted
            return SendResult(
                False,
                certain=not data_started,
                message=f"{type(exc).__name__}: {exc}",
            )
        finally:
            try:
                server.quit()
            except (OSError, smtplib.SMTPException):
                server.close()

    def save_draft(self, draft: Draft) -> SendResult:
        del draft
        return SendResult(False, message="SMTP draft saving is not configured")


def owner_password(*, password_stdin: bool = False) -> str:
    """Read the SMTP password from stdin or a terminal, never from argv."""
    if password_stdin:
        import sys

        value = sys.stdin.readline().rstrip("\r\n")
    else:
        value = getpass.getpass("SMTP password: ")
    if not value:
        raise ValueError("password is required")
    return value

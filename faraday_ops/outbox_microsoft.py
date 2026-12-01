"""Microsoft Graph mail transport using separately granted account tokens."""

from __future__ import annotations

import http.client
import json
import ssl
import time
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote

from . import outbox_grants
from .outbox import Draft, SendResult, ascii_address

GRAPH_HOST = "graph.microsoft.com"
GRAPH_PORT = 443
GRAPH_PREFIX = "/v1.0"
_SCOPE_SEND = "Mail.Send"
_SCOPE_DRAFT = "Mail.ReadWrite"
_SCOPE_READ = "Mail.Read"


class GraphRequestError(ValueError):
    def __init__(self, uncertain: bool) -> None:
        self.uncertain = uncertain
        super().__init__("Microsoft Graph request did not complete.")


def _request(
    method: str,
    path: str,
    *,
    token: str,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    if method not in {"GET", "POST"} or not path.startswith("/me/"):
        raise ValueError("Microsoft Graph request is not allowed.")
    if any(ord(char) < 32 for char in path) or "://" in path or path.startswith("//"):
        raise ValueError("Microsoft Graph request is not allowed.")
    connection = http.client.HTTPSConnection(
        GRAPH_HOST, GRAPH_PORT, context=ssl.create_default_context(), timeout=15
    )
    written = False
    try:
        connection.connect()
        written = True
        connection.putrequest(method, GRAPH_PREFIX + path, skip_accept_encoding=True)
        connection.putheader("Authorization", f"Bearer {token}")
        connection.putheader("Accept", "application/json")
        if body is not None:
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", str(len(body)))
        connection.endheaders(body)
        response = connection.getresponse()
        payload = response.read(2 * 1024 * 1024 + 1)
        if len(payload) > 2 * 1024 * 1024:
            raise GraphRequestError(True)
        return response.status, {key.lower(): value for key, value in response.getheaders()}, payload
    except GraphRequestError:
        raise
    except Exception:  # noqa: BLE001 - HTTP internals can expose credentials in exception text
        raise GraphRequestError(written) from None
    finally:
        connection.close()


def _has_scope(token: dict[str, Any], short_name: str) -> bool:
    scopes = token.get("scope", "")
    if not isinstance(scopes, str):
        return False
    wanted = short_name.casefold()
    return any(item.rsplit("/", 1)[-1].casefold() == wanted for item in scopes.split())


def _headers(draft: Draft) -> dict[str, Any]:
    def recipient(address: str) -> dict[str, dict[str, str]]:
        return {"emailAddress": {"address": ascii_address(address)}}

    return {
        "subject": draft.subject,
        "body": {"contentType": "Text", "content": draft.body},
        "toRecipients": [recipient(address) for address in draft.to],
        "ccRecipients": [recipient(address) for address in draft.cc],
        "bccRecipients": [recipient(address) for address in draft.bcc],
    }


class _TextFromHtml(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() in {"script", "style"}:
            self.hidden += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() in {"script", "style"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


def _plain_body(value: Any) -> str:
    if not isinstance(value, dict):
        return ""
    content = value.get("content")
    if not isinstance(content, str):
        return ""
    if value.get("contentType") == "text":
        return content[:20_000]
    parser = _TextFromHtml()
    parser.feed(content)
    return "".join(parser.parts)[:20_000]


def _address_list(value: Any) -> str:
    if not isinstance(value, list):
        return ""
    rendered = []
    for item in value:
        email = item.get("emailAddress") if isinstance(item, dict) else None
        address = email.get("address") if isinstance(email, dict) else None
        if isinstance(address, str):
            rendered.append(address[:320])
    return ", ".join(rendered)


class MicrosoftTransport:
    name = "microsoft"

    def __init__(self, account: str, grants: dict[str, dict[str, Any]]) -> None:
        self.account = account
        self.grants = dict(grants)
        self.can_send = self._token("send", _SCOPE_SEND) is not None
        self.can_draft = self._token("save_draft", _SCOPE_DRAFT) is not None

    def _token(self, permission: str, scope: str) -> dict[str, Any] | None:
        token = self.grants.get(permission)
        if isinstance(token, dict) and isinstance(token.get("access_token"), str) and _has_scope(token, scope):
            return token
        return None

    def _fresh_token(self, permission: str, scope: str) -> dict[str, Any] | None:
        token = self._token(permission, scope)
        if token is None:
            return None
        expiry = token.get("expires_at")
        if isinstance(expiry, (int, float)) and expiry - time.time() < 60:
            self.grants[permission] = outbox_grants.refresh(self.account, permission)
            return self._token(permission, scope)
        return token

    @staticmethod
    def _json(status: int, body: bytes) -> dict[str, Any]:
        if status < 200 or status >= 300:
            raise ValueError(f"Microsoft Graph returned HTTP {status}.")
        try:
            value = json.loads(body.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise ValueError("Microsoft Graph returned unreadable data.") from None
        if not isinstance(value, dict):
            raise ValueError("Microsoft Graph returned unreadable data.")
        return value

    def send(self, draft: Draft) -> SendResult:
        try:
            send_token = self._fresh_token("send", _SCOPE_SEND)
            if send_token is None:
                return SendResult(False, certain=True, message="sending is not enabled for this account")
            draft_token = self._fresh_token("save_draft", _SCOPE_DRAFT)
            payload = _headers(draft)
            if draft_token is None:
                status, _, _ = _request(
                    "POST",
                    "/me/sendMail",
                    token=send_token["access_token"],
                    body=json.dumps({"message": payload, "saveToSentItems": True}).encode("utf-8"),
                )
                if status == 202:
                    return SendResult(True, message="accepted")
                return SendResult(
                    False,
                    certain=status < 500,
                    message=f"Microsoft Graph returned HTTP {status}.",
                )

            create_status, _, create_body = _request(
                "POST",
                "/me/messages",
                token=draft_token["access_token"],
                body=json.dumps(payload).encode("utf-8"),
            )
            created = self._json(create_status, create_body)
            message_id = created.get("id")
            if create_status != 201 or not isinstance(message_id, str) or not message_id:
                return SendResult(False, certain=True, message="Microsoft Graph did not create a draft.")
            encoded_id = quote(message_id, safe="")
            send_status, _, _ = _request(
                "POST",
                f"/me/messages/{encoded_id}/send",
                token=send_token["access_token"],
            )
            if send_status == 202:
                return SendResult(True, message="accepted")
            return SendResult(
                False,
                certain=send_status < 500,
                message=f"Microsoft Graph returned HTTP {send_status}.",
            )
        except GraphRequestError as exc:
            return SendResult(False, certain=not exc.uncertain, message=str(exc))
        except (KeyError, TypeError, ValueError) as exc:
            return SendResult(False, certain=True, message=str(exc))

    def save_draft(self, draft: Draft) -> SendResult:
        try:
            token = self._fresh_token("save_draft", _SCOPE_DRAFT)
            if token is None:
                return SendResult(False, certain=True, message="draft saving is not enabled for this account")
            status, _, body = _request(
                "POST",
                "/me/messages",
                token=token["access_token"],
                body=json.dumps(_headers(draft)).encode("utf-8"),
            )
            value = self._json(status, body)
            message_id = value.get("id")
            if status != 201 or not isinstance(message_id, str) or not message_id:
                return SendResult(False, certain=True, message="Microsoft Graph did not create a draft.")
            return SendResult(True, message_id=message_id, message="draft saved")
        except GraphRequestError as exc:
            return SendResult(False, certain=not exc.uncertain, message=str(exc))
        except (KeyError, TypeError, ValueError) as exc:
            return SendResult(False, certain=True, message=str(exc))

    def read_one(self, message_id: str) -> dict[str, str]:
        token = self._fresh_token("read_one", _SCOPE_READ)
        if token is None:
            raise ValueError("reading a whole message is not enabled for this account")
        if not isinstance(message_id, str) or not message_id or len(message_id) > 500:
            raise ValueError("message ID is invalid")
        path = "/me/messages/" + quote(message_id, safe="") + "?" + (
            "$select=from,toRecipients,ccRecipients,subject,receivedDateTime,internetMessageId,"
            "internetMessageHeaders,body"
        )
        status, _, body = _request("GET", path, token=token["access_token"])
        message = self._json(status, body)
        sender = message.get("from", {})
        sender_email = sender.get("emailAddress", {}) if isinstance(sender, dict) else {}
        headers = message.get("internetMessageHeaders", [])
        header_values = {
            entry.get("name", "").casefold(): entry.get("value", "")
            for entry in headers
            if isinstance(entry, dict)
        } if isinstance(headers, list) else {}
        return {
            "From": str(sender_email.get("address", ""))[:320],
            "To": _address_list(message.get("toRecipients")),
            "Cc": _address_list(message.get("ccRecipients")),
            "Subject": str(message.get("subject", ""))[:300],
            "Date": str(header_values.get("date", message.get("receivedDateTime", "")))[:100],
            "Message-ID": str(
                header_values.get("message-id", message.get("internetMessageId", ""))
            )[:500],
            "References": str(header_values.get("references", ""))[:4000],
            "body": _plain_body(message.get("body")),
        }

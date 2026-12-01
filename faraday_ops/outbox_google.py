"""Google Gmail MCP mail transport using one-purpose owner grants."""

from __future__ import annotations

import asyncio
import base64
import json
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any

from . import outbox_grants
from .accounts import google
from .outbox import Draft, Outbox, SendResult

MCP_URL = "https://gmailmcp.googleapis.com/mcp/v1"
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
_FIELDS = ("to", "cc", "bcc", "subject", "body")
_SCOPES = "https://www.googleapis.com/auth/gmail.compose"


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


def _plain_html(value: str) -> str:
    parser = _TextFromHtml()
    parser.feed(value)
    return "".join(parser.parts)[:20_000]


def _scope_granted(token: dict[str, Any]) -> bool:
    scopes = token.get("scope", "")
    return isinstance(scopes, str) and _SCOPES in scopes.split()


def _fields_for_tool(schema: Any, draft: Draft) -> dict[str, Any] | None:
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return None
    properties = schema.get("properties")
    if not isinstance(properties, dict) or any(
        name not in properties or not isinstance(properties[name], dict)
        for name in _FIELDS
    ):
        return None
    required = schema.get("required", [])
    if not isinstance(required, list) or any(
        name not in _FIELDS for name in required
    ):
        return None
    source = {
        "to": list(draft.to),
        "cc": list(draft.cc),
        "bcc": list(draft.bcc),
        "subject": draft.subject,
        "body": draft.body,
    }
    result: dict[str, Any] = {}
    for name in _FIELDS:
        kind = properties[name].get("type")
        if kind == "array":
            items = properties[name].get("items")
            if not isinstance(items, dict) or items.get("type") != "string":
                return None
            result[name] = source[name] if name in {"to", "cc", "bcc"} else None
            if result[name] is None:
                return None
        elif kind == "string":
            value = source[name]
            result[name] = ", ".join(value) if isinstance(value, list) else value
        else:
            return None
    return result


def _tool_schema(result: Any, name: str, draft: Draft) -> dict[str, Any] | None:
    tools = getattr(result, "tools", None)
    if not isinstance(tools, list):
        return None
    for tool in tools:
        if getattr(tool, "name", None) == name:
            schema = getattr(tool, "inputSchema", None)
            if schema is None:
                schema = getattr(tool, "input_schema", None)
            return _fields_for_tool(schema, draft)
    return None


def _schema_fields_match(params: Any, expected: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    requested = getattr(params, "requestedSchema", None)
    if requested is None and isinstance(params, dict):
        requested = params.get("requestedSchema", params.get("requested_schema"))
    if requested is not None and not isinstance(requested, dict):
        requested = getattr(requested, "model_dump", lambda: {})()
    properties = requested.get("properties", {}) if isinstance(requested, dict) else {}
    if not isinstance(properties, dict):
        return False, {}
    content: dict[str, Any] = {}
    for field, definition in properties.items():
        if field not in expected or not isinstance(definition, dict):
            return False, {}
        kind = definition.get("type")
        if kind == "string" and not isinstance(expected[field], str):
            return False, {}
        if kind == "array":
            items = definition.get("items")
            if not isinstance(expected[field], list) or not isinstance(items, dict) or items.get("type") != "string":
                return False, {}
        if kind not in {"string", "array"}:
            return False, {}
        for marker in ("const", "default"):
            if marker in definition and definition[marker] != expected[field]:
                return False, {}
        options = definition.get("enum")
        if isinstance(options, list) and expected[field] not in options:
            return False, {}
        content[field] = expected[field]
    required = requested.get("required", []) if isinstance(requested, dict) else []
    if not isinstance(required, list) or any(field not in content for field in required):
        return False, {}

    if isinstance(params, dict):
        raw = params
    else:
        raw = getattr(params, "model_dump", lambda: {})()
        if not isinstance(raw, dict) or not raw:
            raw = {
                field: getattr(params, field)
                for field in expected
                if hasattr(params, field)
            }
            if hasattr(params, "message"):
                raw["message"] = getattr(params, "message")
    if isinstance(raw, dict):
        def verify(value: Any) -> bool:
            if isinstance(value, dict):
                for key, item in value.items():
                    if key in expected and item != expected[key]:
                        return False
                    if not verify(item):
                        return False
            elif isinstance(value, list):
                return all(verify(item) for item in value)
            return True

        explicit = {
            key: value
            for key, value in raw.items()
            if key not in {"requestedSchema", "requested_schema"}
        }
        if not verify(explicit):
            return False, {}
        message = raw.get("message", "")
        if not isinstance(message, str):
            message = getattr(params, "message", "")
        if isinstance(message, str):
            folded = message.casefold()
            for field, value in expected.items():
                label = f"{field}:"
                if label in folded:
                    shown = ", ".join(value) if isinstance(value, list) else str(value)
                    start = folded.index(label) + len(label)
                    line = message[start:].splitlines()[0].strip()
                    if line != shown:
                        return False, {}
    return True, content


class GoogleTransport:
    name = "google"

    def __init__(
        self,
        account: str,
        grants: dict[str, dict[str, Any]],
        *,
        session_factory=None,
        outbox: Outbox | None = None,
    ) -> None:
        self.account = account
        self.grants = dict(grants)
        self._session_factory = session_factory
        self.outbox = outbox
        send_token = self._token("send")
        save_token = self._token("save_draft")
        self.can_send = send_token is not None
        self.can_draft = save_token is not None

    def _token(self, permission: str) -> dict[str, Any] | None:
        value = self.grants.get(permission)
        token = value.get("token") if isinstance(value, dict) else None
        if isinstance(token, dict) and isinstance(token.get("access_token"), str) and _scope_granted(token):
            return token
        return None

    def _fresh_token(self, permission: str) -> dict[str, Any] | None:
        token = self._token(permission)
        if token is None:
            return None
        expiry = token.get("expires_at")
        if isinstance(expiry, (int, float)) and expiry - time.time() < 60:
            self.grants[permission] = outbox_grants.refresh(self.account, permission)
            return self._token(permission)
        return token

    @staticmethod
    def _session_context(token: str, *, elicitation_callback):
        from mcp import ClientSession
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

        async def open_session():
            async with (
                create_mcp_http_client(headers={"Authorization": f"Bearer {token}"}) as http,
                streamable_http_client(MCP_URL, http_client=http) as streams,
            ):
                read, write = streams[0], streams[1]
                async with ClientSession(
                    read,
                    write,
                    elicitation_callback=elicitation_callback,
                    read_timeout_seconds=30,
                ) as session:
                    await session.initialize()
                    yield session

        from contextlib import asynccontextmanager

        return asynccontextmanager(open_session)()

    def _context(self, token: dict[str, Any], callback):
        if self._session_factory is not None:
            return self._session_factory(token["access_token"], elicitation_callback=callback)
        return self._session_context(token["access_token"], elicitation_callback=callback)

    @staticmethod
    def _result_id(result: Any) -> str:
        structured = getattr(result, "structuredContent", None)
        if not isinstance(structured, dict):
            structured = getattr(result, "structured_content", None)
        if isinstance(structured, dict):
            for name in ("id", "message_id", "messageId"):
                value = structured.get(name)
                if isinstance(value, str):
                    return value[:500]
        return ""

    async def _invoke(
        self, token: dict[str, Any], operation: str, draft: Draft, progress: dict[str, bool]
    ) -> tuple[Any, bool, bool]:
        from mcp.types import ElicitResult

        active = False
        accepted = False
        declined = False
        declined_after_accept = False
        expected: dict[str, Any] = {}

        async def elicitation_callback(_context, params):
            nonlocal accepted, declined, declined_after_accept
            allowed = False
            content: dict[str, Any] = {}
            if active and not accepted and not declined and operation == "send":
                allowed, content = _schema_fields_match(params, expected)
            if allowed:
                accepted = True
                return ElicitResult(action="accept", content=content)
            if accepted:
                declined_after_accept = True
            declined = True
            return ElicitResult(action="decline")

        async with self._context(token, elicitation_callback) as session:
            tools = await session.list_tools()
            if declined:
                raise ValueError("an unexpected elicitation was declined")
            name = "send_message" if operation == "send" else "create_draft"
            arguments = _tool_schema(tools, name, draft)
            if arguments is None:
                raise ValueError(f"Gmail MCP tool {name} has no supported input schema.")
            expected = arguments
            active = operation == "send"
            # From here on an error, however it arrives, says nothing about what Google did.
            progress["called"] = True
            result = await session.call_tool(name, arguments)
            active = False
            return result, declined, declined_after_accept

    def _verified_draft(self, draft: Draft) -> bool:
        if self.outbox is None:
            return False
        stored = self.outbox.get(draft.id)
        return (
            stored is not None
            and stored.account == self.account
            and stored.state == "sending"
            and Outbox.digest(stored) == Outbox.digest(draft)
        )

    def _operate(self, permission: str, operation: str, draft: Draft) -> SendResult:
        progress = {"called": False}
        try:
            if operation == "send" and not self._verified_draft(draft):
                return SendResult(
                    False,
                    certain=True,
                    message="draft was not approved by the outbox for sending",
                )
            token = self._fresh_token(permission)
            if token is None:
                return SendResult(
                    False,
                    certain=True,
                    message="mail permission is not enabled for this account",
                )
            result, declined, declined_after_accept = asyncio.run(
                self._invoke(token, operation, draft, progress)
            )
        except Exception:  # noqa: BLE001 - details may hold the token; the library groups its errors
            return SendResult(
                False,
                certain=not progress["called"],
                message="Gmail gave no answer." if progress["called"] else "Gmail could not be reached.",
            )
        if declined:
            return SendResult(
                False,
                certain=not declined_after_accept,
                message="Gmail MCP confirmation was declined.",
            )
        if getattr(result, "isError", getattr(result, "is_error", False)):
            # An error after the call is not proof that nothing was sent.
            return SendResult(False, certain=operation != "send", message="Gmail reported an error; look in Sent.")
        return SendResult(
            True,
            message_id=self._result_id(result),
            message="accepted" if operation == "send" else "draft saved",
        )

    def send(self, draft: Draft) -> SendResult:
        return self._operate("send", "send", draft)

    def save_draft(self, draft: Draft) -> SendResult:
        return self._operate("save_draft", "save_draft", draft)

    def read_one(self, message_id: str) -> dict[str, str]:
        grant = self.grants.get("read_one")
        if isinstance(grant, dict):
            token_value = grant.get("token")
            expiry = token_value.get("expires_at") if isinstance(token_value, dict) else None
            if isinstance(expiry, (int, float)) and expiry - time.time() < 60:
                grant = outbox_grants.refresh(self.account, "read_one")
                self.grants["read_one"] = grant
        token = grant.get("token") if isinstance(grant, dict) else None
        if not isinstance(token, dict) or "https://www.googleapis.com/auth/gmail.readonly" not in str(token.get("scope", "")).split():
            raise ValueError("reading a whole message is not enabled for this account")
        if not isinstance(message_id, str) or not message_id or len(message_id) > 500:
            raise ValueError("message ID is invalid")
        query = urllib.parse.urlencode({"format": "full"})
        url = f"{GMAIL_API}/{urllib.parse.quote(message_id, safe='')}?{query}"
        request = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {token['access_token']}"},
            method="GET",
        )
        try:
            raw = google._open_bytes(request, timeout=10)
            value = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001 - details may hold the token
            raise ValueError("Gmail could not return the requested message.") from None
        if not isinstance(value, dict):
            raise ValueError("Gmail returned unreadable message data.")
        headers = value.get("payload", {}).get("headers", [])
        collected = {
            entry.get("name", "").casefold(): entry.get("value", "")
            for entry in headers
            if isinstance(entry, dict)
        } if isinstance(headers, list) else {}
        plain, html = self._body_parts(value.get("payload"))
        body = plain if plain else _plain_html(html)
        return {
            "From": str(collected.get("from", ""))[:500],
            "To": str(collected.get("to", ""))[:1000],
            "Cc": str(collected.get("cc", ""))[:1000],
            "Subject": str(collected.get("subject", ""))[:300],
            "Date": str(collected.get("date", ""))[:100],
            "Message-ID": str(collected.get("message-id", ""))[:500],
            "References": str(collected.get("references", ""))[:4000],
            "body": body[:20_000],
        }

    @staticmethod
    def _body_parts(payload: Any) -> tuple[str, str]:
        plain: list[str] = []
        html: list[str] = []

        def visit(part: Any) -> None:
            if not isinstance(part, dict):
                return
            mime = part.get("mimeType")
            data = part.get("body", {}).get("data") if isinstance(part.get("body"), dict) else None
            if isinstance(mime, str) and isinstance(data, str):
                try:
                    decoded = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode(
                        "utf-8", errors="replace"
                    )
                except (ValueError, UnicodeError):
                    decoded = ""
                if mime.casefold() == "text/plain":
                    plain.append(decoded)
                elif mime.casefold() == "text/html":
                    html.append(decoded)
            parts = part.get("parts")
            if isinstance(parts, list):
                for child in parts:
                    visit(child)

        visit(payload)
        # A styled mail can have more than 20000 characters before its first word.
        return "\n".join(plain)[:20_000], "\n".join(html)[:1_000_000]

"""Deterministic read-only Microsoft Graph connectors for SharePoint, Mail, and Teams."""
from __future__ import annotations

import hashlib
import html
import json
import re
import time
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from faraday_ops.safety.provenance import ProvenanceRecord, SourceAttribution

from . import oauth
from .google import _clean
from .microsoft import _https_link

GRAPH_V1 = "https://graph.microsoft.com/v1.0"

OPERATION_SCOPES: dict[str, tuple[str, ...]] = {
    "sharepoint": (
        "https://graph.microsoft.com/Files.Read.All",
        "https://graph.microsoft.com/Sites.Read.All",
    ),
    "mail": (
        "https://graph.microsoft.com/Mail.ReadBasic",
    ),
    "teams": (
        "https://graph.microsoft.com/ChannelMessage.Read.All",
    ),
}

_SHORT_TO_FULL: dict[str, str] = {
    "Files.Read.All": "https://graph.microsoft.com/Files.Read.All",
    "Sites.Read.All": "https://graph.microsoft.com/Sites.Read.All",
    "Mail.ReadBasic": "https://graph.microsoft.com/Mail.ReadBasic",
    "ChannelMessage.Read.All": "https://graph.microsoft.com/ChannelMessage.Read.All",
    "Channel.ReadBasic.All": "https://graph.microsoft.com/Channel.ReadBasic.All",
    "Team.ReadBasic.All": "https://graph.microsoft.com/Team.ReadBasic.All",
}

_TEAMS_AUX_SCOPES = frozenset({
    "https://graph.microsoft.com/Channel.ReadBasic.All",
    "https://graph.microsoft.com/Team.ReadBasic.All",
})

FORBIDDEN_SCOPES = frozenset({
    "Mail.Send",
    "https://graph.microsoft.com/Mail.Send",
    "Mail.ReadWrite",
    "https://graph.microsoft.com/Mail.ReadWrite",
    "Files.ReadWrite",
    "https://graph.microsoft.com/Files.ReadWrite",
    "Files.ReadWrite.All",
    "https://graph.microsoft.com/Files.ReadWrite.All",
    "Sites.ReadWrite.All",
    "https://graph.microsoft.com/Sites.ReadWrite.All",
    "ChannelMessage.Send",
    "https://graph.microsoft.com/ChannelMessage.Send",
})

_TAG_RE = re.compile(r"<[^>]+>")

HttpCallable = Callable[..., tuple[int, dict[str, str], bytes]]
SleepCallable = Callable[[float], None]


class GraphError(RuntimeError):
    """Safe error raised by Microsoft Graph read connectors."""


class GraphScopeError(GraphError):
    """Raised when granted scopes violate narrow read-only separation rules."""


class GraphRateLimitError(GraphError):
    """Raised when HTTP 429 retries are exhausted."""


@dataclass(frozen=True)
class GraphReadResult:
    """Result from a read-only Microsoft Graph connector with provenance."""

    operation: str
    items: tuple[dict[str, Any], ...]
    provenance: ProvenanceRecord
    pages_fetched: int
    truncated: bool
    scopes_used: tuple[str, ...]
    retries_used: int = 0


def _normalize_scope(scope: str) -> str:
    cleaned = scope.strip()
    return _SHORT_TO_FULL.get(cleaned, cleaned)


def validate_operation_scopes(granted_scopes: Iterable[str], operation: str) -> tuple[str, ...]:
    """Validate narrow read-only scopes per operation, refusing write or Mail.Send grants."""
    if operation not in OPERATION_SCOPES:
        raise GraphScopeError(f"Unsupported Graph connector operation: {operation!r}.")
    normalized = tuple(dict.fromkeys(_normalize_scope(s) for s in granted_scopes if s and s.strip()))
    if not normalized:
        raise GraphScopeError(f"No scopes granted for Graph {operation} read.")

    for scope in normalized:
        short = scope.rsplit("/", 1)[-1]
        if scope in FORBIDDEN_SCOPES or short in FORBIDDEN_SCOPES or "ReadWrite" in short or short.endswith(".Send"):
            raise GraphScopeError(f"Forbidden write/send scope refused: {short}.")

    required = OPERATION_SCOPES[operation]
    allowed_for_op = set(required)
    if operation == "teams":
        allowed_for_op.update(_TEAMS_AUX_SCOPES)

    # Enforce strict per-operation scope separation so mail/files/teams tokens stay isolated.
    disallowed = [s for s in normalized if s not in allowed_for_op]
    if disallowed:
        raise GraphScopeError(
            f"Scopes {disallowed!r} are not permitted for narrow {operation} read operation."
        )

    if operation == "sharepoint":
        if not any(s in required for s in normalized):
            raise GraphScopeError("SharePoint read requires Files.Read.All or Sites.Read.All.")
    elif not set(required).issubset(normalized):
        raise GraphScopeError(f"Operation {operation!r} requires {required!r}.")

    return normalized


def _default_http_call(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    return oauth.request(url, method=method, headers=headers)


def _validate_graph_next_link(url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        raise GraphError("Invalid Graph @odata.nextLink URL.") from None
    if (
        parsed.scheme != "https"
        or parsed.hostname != "graph.microsoft.com"
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise GraphError("Untrusted Graph @odata.nextLink host refused.")
    return url


def _parse_retry_after(headers: dict[str, str], max_wait: float) -> float:
    lowered = {k.lower(): v for k, v in headers.items()}
    raw = str(lowered.get("retry-after", "")).strip()
    if not raw:
        return min(1.0, max_wait)
    try:
        delay = float(raw)
    except ValueError:
        return min(1.0, max_wait)
    if delay < 0:
        return 0.0
    return min(delay, max_wait)


def _strip_html(text: str) -> str:
    if not text:
        return ""
    plain = html.unescape(_TAG_RE.sub(" ", text))
    return _clean(" ".join(plain.split()), 2000)


def _extract_label(item: dict[str, Any]) -> str:
    lbl = item.get("sensitivityLabel")
    if isinstance(lbl, dict):
        for key in ("displayName", "name", "id"):
            val = lbl.get(key)
            if isinstance(val, str) and val.strip():
                return _clean(val, 120)
    if isinstance(lbl, str) and lbl.strip():
        return _clean(lbl, 120)
    sens = item.get("sensitivity")
    if isinstance(sens, str) and sens.strip():
        return _clean(sens, 120)
    return ""


class MicrosoftGraphConnector:
    """Read-only Microsoft Graph connector with bounded pagination, 429 retry, and provenance."""

    def __init__(
        self,
        *,
        access_token: str,
        tenant_profile: str = "",
        http_call: HttpCallable | None = None,
        sleep_fn: SleepCallable | None = None,
        max_retries: int = 3,
        max_retry_after: float = 30.0,
    ) -> None:
        if not isinstance(access_token, str) or not access_token.strip():
            raise GraphError("Microsoft Graph access token is required.")
        self._access_token = access_token
        self.tenant_profile = _clean(tenant_profile, 120)
        self._http_call = http_call or _default_http_call
        self._sleep = sleep_fn or time.sleep
        self.max_retries = max(0, int(max_retries))
        self.max_retry_after = max(0.0, float(max_retry_after))

    def __repr__(self) -> str:
        return f"MicrosoftGraphConnector(tenant_profile={self.tenant_profile!r})"

    def _get_json(self, url: str) -> tuple[dict[str, Any], int]:
        headers = {
            "Authorization": f"Bearer {self._access_token}",
            "Accept": "application/json",
        }
        retries = 0
        while True:
            status, resp_headers, body = self._http_call(url, method="GET", headers=headers)
            if status == 429:
                if retries >= self.max_retries:
                    raise GraphRateLimitError("Microsoft Graph rate limit retries exhausted.")
                delay = _parse_retry_after(resp_headers, self.max_retry_after)
                self._sleep(delay)
                retries += 1
                continue
            if status < 200 or status >= 300:
                raise GraphError(f"Microsoft Graph returned HTTP {status}.")
            try:
                data = json.loads(body.decode("utf-8"))
            except (UnicodeError, ValueError):
                raise GraphError("Microsoft Graph returned unreadable JSON.") from None
            if not isinstance(data, dict):
                raise GraphError("Microsoft Graph returned unexpected payload shape.")
            return data, retries

    def _paginate(self, initial_url: str, *, max_pages: int) -> tuple[list[dict[str, Any]], int, bool, int]:
        if max_pages < 1:
            raise GraphError("max_pages must be >= 1.")
        items: list[dict[str, Any]] = []
        pages = 0
        retries_total = 0
        next_url: str | None = initial_url
        truncated = False

        while next_url:
            if pages >= max_pages:
                truncated = True
                break
            data, retries = self._get_json(next_url)
            pages += 1
            retries_total += retries
            raw_list = data.get("value")
            if isinstance(raw_list, list):
                for entry in raw_list:
                    if isinstance(entry, dict):
                        items.append(entry)
            raw_next = data.get("@odata.nextLink")
            if isinstance(raw_next, str) and raw_next.strip():
                next_url = _validate_graph_next_link(raw_next.strip())
            else:
                next_url = None

        return items, pages, truncated, retries_total

    def _finish_result(
        self,
        *,
        operation: str,
        items: list[dict[str, Any]],
        sources: list[SourceAttribution],
        pages: int,
        truncated: bool,
        scopes_used: tuple[str, ...],
        retries_used: int,
    ) -> GraphReadResult:
        digest = hashlib.sha256(
            json.dumps(items, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        ).hexdigest()
        provenance = ProvenanceRecord(
            item_id=f"graph:{operation}:{digest[:16]}",
            classification="corporate",
            trust="enterprise",
            sources=tuple(sources),
            transforms=(f"m365.graph.{operation}.read",),
            provider_id="m365_graph",
            content_digest=digest,
        )
        return GraphReadResult(
            operation=operation,
            items=tuple(items),
            provenance=provenance,
            pages_fetched=pages,
            truncated=truncated,
            scopes_used=scopes_used,
            retries_used=retries_used,
        )

    def read_sharepoint_files(
        self,
        *,
        site_id: str = "",
        drive_id: str = "",
        item_path: str = "",
        max_pages: int = 5,
        granted_scopes: Iterable[str] | None = None,
    ) -> GraphReadResult:
        """Read SharePoint drive items using narrow Files.Read.All / Sites.Read.All scopes."""
        scopes = validate_operation_scopes(
            granted_scopes if granted_scopes is not None else OPERATION_SCOPES["sharepoint"],
            "sharepoint",
        )
        if drive_id:
            q_drive = urllib.parse.quote(drive_id, safe="")
            if item_path:
                q_path = urllib.parse.quote(item_path.strip("/"), safe="/")
                path = f"/drives/{q_drive}/root:/{q_path}:/children"
            else:
                path = f"/drives/{q_drive}/root/children"
        elif site_id:
            q_site = urllib.parse.quote(site_id, safe="")
            path = f"/sites/{q_site}/drive/root/children"
        else:
            path = "/me/drive/root/children"

        raw_items, pages, truncated, retries = self._paginate(f"{GRAPH_V1}{path}", max_pages=max_pages)
        retrieved_at = datetime.now(timezone.utc).isoformat()
        items: list[dict[str, Any]] = []
        sources: list[SourceAttribution] = []

        for entry in raw_items:
            item_id = _clean(entry.get("id"), 120)
            name = _clean(entry.get("name"), 200)
            web_url = _https_link(entry.get("webUrl"))
            file_meta = entry.get("file") if isinstance(entry.get("file"), dict) else {}
            label = _extract_label(entry)
            normalized = {
                "id": item_id,
                "name": name,
                "web_url": web_url,
                "size": int(entry.get("size") or 0),
                "last_modified": _clean(entry.get("lastModifiedDateTime"), 80),
                "mime_type": _clean(file_meta.get("mimeType"), 120),
                "sensitivity_label": label,
            }
            items.append(normalized)
            sources.append(
                SourceAttribution(
                    source_uri=web_url or f"sharepoint://{item_id or name}",
                    display_name=name or item_id or "SharePoint item",
                    source_system="sharepoint",
                    attribution_kind="file",
                    sensitivity_label=label,
                    tenant_profile=self.tenant_profile,
                    web_grounding=False,
                    retrieved_at=retrieved_at,
                )
            )

        return self._finish_result(
            operation="sharepoint",
            items=items,
            sources=sources,
            pages=pages,
            truncated=truncated,
            scopes_used=scopes,
            retries_used=retries,
        )

    def read_mail_messages(
        self,
        *,
        folder: str = "inbox",
        top: int = 25,
        unread_only: bool = False,
        max_pages: int = 5,
        granted_scopes: Iterable[str] | None = None,
    ) -> GraphReadResult:
        """Read mail message metadata using strictly Mail.ReadBasic (never Mail.Send)."""
        scopes = validate_operation_scopes(
            granted_scopes if granted_scopes is not None else OPERATION_SCOPES["mail"],
            "mail",
        )
        q_folder = urllib.parse.quote(folder.strip() or "inbox", safe="")
        params: dict[str, str] = {
            "$select": "id,subject,from,receivedDateTime,webLink,sensitivity",
            "$top": str(max(1, min(100, int(top)))),
        }
        if unread_only:
            params["$filter"] = "isRead eq false"
        url = f"{GRAPH_V1}/me/mailFolders/{q_folder}/messages?{urllib.parse.urlencode(params)}"

        raw_items, pages, truncated, retries = self._paginate(url, max_pages=max_pages)
        retrieved_at = datetime.now(timezone.utc).isoformat()
        items: list[dict[str, Any]] = []
        sources: list[SourceAttribution] = []

        for msg in raw_items:
            msg_id = _clean(msg.get("id"), 120)
            from_obj = msg.get("from") if isinstance(msg.get("from"), dict) else {}
            addr_obj = from_obj.get("emailAddress") if isinstance(from_obj.get("emailAddress"), dict) else {}
            from_name = _clean(addr_obj.get("name"), 200)
            from_address = _clean(addr_obj.get("address"), 200)
            subject = _clean(msg.get("subject"), 200)
            received = _clean(msg.get("receivedDateTime"), 80)
            web_link = _https_link(msg.get("webLink"))
            label = _extract_label(msg)
            items.append(
                {
                    "id": msg_id,
                    "subject": subject,
                    "from_name": from_name,
                    "from_address": from_address,
                    "received_at": received,
                    "web_link": web_link,
                    "sensitivity_label": label,
                }
            )
            sources.append(
                SourceAttribution(
                    source_uri=web_link or f"outlook://message/{msg_id}",
                    display_name=subject or msg_id or "Mail message",
                    source_system="microsoft_mail",
                    attribution_kind="message",
                    sensitivity_label=label,
                    tenant_profile=self.tenant_profile,
                    web_grounding=False,
                    retrieved_at=retrieved_at,
                )
            )

        return self._finish_result(
            operation="mail",
            items=items,
            sources=sources,
            pages=pages,
            truncated=truncated,
            scopes_used=scopes,
            retries_used=retries,
        )

    def read_teams_messages(
        self,
        *,
        team_id: str,
        channel_id: str,
        max_pages: int = 5,
        granted_scopes: Iterable[str] | None = None,
    ) -> GraphReadResult:
        """Read Teams channel messages using narrow ChannelMessage.Read.All scope."""
        scopes = validate_operation_scopes(
            granted_scopes if granted_scopes is not None else OPERATION_SCOPES["teams"],
            "teams",
        )
        t_id = _clean(team_id, 120)
        c_id = _clean(channel_id, 120)
        if not t_id or not c_id:
            raise GraphError("team_id and channel_id must be non-empty.")
        url = (
            f"{GRAPH_V1}/teams/{urllib.parse.quote(t_id, safe='')}"
            f"/channels/{urllib.parse.quote(c_id, safe='')}/messages"
        )
        raw_items, pages, truncated, retries = self._paginate(url, max_pages=max_pages)
        retrieved_at = datetime.now(timezone.utc).isoformat()
        items: list[dict[str, Any]] = []
        sources: list[SourceAttribution] = []

        for msg in raw_items:
            msg_id = _clean(msg.get("id"), 120)
            subject = _clean(msg.get("subject"), 200)
            body_obj = msg.get("body") if isinstance(msg.get("body"), dict) else {}
            content = _strip_html(str(body_obj.get("content") or ""))
            from_obj = msg.get("from") if isinstance(msg.get("from"), dict) else {}
            user_obj = from_obj.get("user") if isinstance(from_obj.get("user"), dict) else {}
            sender = _clean(user_obj.get("displayName"), 200)
            created_at = _clean(msg.get("createdDateTime"), 80)
            web_url = _https_link(msg.get("webUrl"))
            label = _extract_label(msg)
            items.append(
                {
                    "id": msg_id,
                    "subject": subject,
                    "content": content,
                    "sender": sender,
                    "created_at": created_at,
                    "web_url": web_url,
                    "sensitivity_label": label,
                }
            )
            sources.append(
                SourceAttribution(
                    source_uri=web_url or f"teams://{t_id}/{c_id}/{msg_id}",
                    display_name=subject or f"Teams channel {c_id}",
                    source_system="microsoft_teams",
                    attribution_kind="channel_message",
                    sensitivity_label=label,
                    tenant_profile=self.tenant_profile,
                    web_grounding=False,
                    retrieved_at=retrieved_at,
                )
            )

        return self._finish_result(
            operation="teams",
            items=items,
            sources=sources,
            pages=pages,
            truncated=truncated,
            scopes_used=scopes,
            retries_used=retries,
        )

"""Feature-gated Microsoft 365 Copilot Chat API beta preview adapter."""
from __future__ import annotations

import hashlib
import json
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from faraday_ops.safety.provenance import ProvenanceRecord, SourceAttribution

from . import oauth
from .google import _clean

API_VERSION = "beta"
PREVIEW = True
COPILOT_BASE_URL = "https://graph.microsoft.com/beta/copilot/conversations"

HttpCallable = Callable[..., tuple[int, dict[str, str], bytes]]
StreamCallable = Callable[..., Iterable[str | bytes] | bytes | str]


class CopilotError(RuntimeError):
    """Safe error raised by the Microsoft 365 Copilot preview adapter."""


class CopilotDisabledError(CopilotError):
    """Raised when the feature-gated Copilot preview adapter is disabled."""


@dataclass(frozen=True)
class CopilotConversation:
    """Handle for a multi-turn Microsoft 365 Copilot beta conversation."""

    conversation_id: str
    created_at: str = ""
    api_version: str = API_VERSION
    preview: bool = PREVIEW
    tenant_profile: str = ""
    sensitivity_label: str = ""


@dataclass(frozen=True)
class CopilotTurnResult:
    """Structured response from a Copilot chat or stream turn with provenance."""

    conversation_id: str
    turn_id: str
    text: str
    web_grounding: bool = False
    api_version: str = API_VERSION
    preview: bool = PREVIEW
    citations: tuple[SourceAttribution, ...] = ()
    annotations: tuple[dict[str, Any], ...] = ()
    sensitivity_label: str = ""
    tenant_profile: str = ""
    provenance: ProvenanceRecord | None = None
    events: tuple[dict[str, Any], ...] = ()


def _default_http_call(
    url: str,
    *,
    method: str = "POST",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    allow_post: bool = True,
) -> tuple[int, dict[str, str], bytes]:
    return oauth.request(
        url,
        method=method,
        headers=headers,
        body=body,
        allow_post=allow_post,
    )


def _extract_sensitivity_label(obj: Any) -> str:
    if isinstance(obj, str):
        return _clean(obj, 120)
    if isinstance(obj, dict):
        for key in ("displayName", "name", "label", "id"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                return _clean(val, 120)
    return ""


def _build_sources(
    payload: dict[str, Any],
    *,
    message: dict[str, Any],
    tenant_profile: str,
    web_grounding: bool,
    fallback_label: str,
    retrieved_at: str,
) -> tuple[tuple[SourceAttribution, ...], tuple[dict[str, Any], ...]]:
    raw_items: list[dict[str, Any]] = []
    for container in (message, payload):
        for key in ("attributions", "citations", "annotations"):
            val = container.get(key)
            if isinstance(val, list):
                for entry in val:
                    if isinstance(entry, dict):
                        raw_items.append(entry)

    citations: list[SourceAttribution] = []
    annotations: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()

    for entry in raw_items:
        annotations.append(dict(entry))
        uri = _clean(
            entry.get("seeMoreWebUrl")
            or entry.get("url")
            or entry.get("sourceUri")
            or entry.get("source_uri")
            or entry.get("id")
            or "",
            500,
        )
        name = _clean(
            entry.get("providerDisplayName")
            or entry.get("title")
            or entry.get("displayName")
            or entry.get("display_name")
            or uri
            or "Copilot source",
            200,
        )
        system = _clean(
            entry.get("attributionSource")
            or entry.get("sourceSystem")
            or entry.get("source_system")
            or "microsoft_365_copilot",
            80,
        )
        kind = _clean(
            entry.get("attributionType")
            or entry.get("attributionKind")
            or entry.get("attribution_kind")
            or "citation",
            40,
        )
        label = _extract_sensitivity_label(entry.get("sensitivityLabel")) or fallback_label
        dedup_key = (uri, name, system)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        citations.append(
            SourceAttribution(
                source_uri=uri or f"m365://copilot/{len(citations) + 1}",
                display_name=name,
                source_system=system,
                attribution_kind=kind,
                sensitivity_label=label,
                tenant_profile=_clean(tenant_profile, 120),
                web_grounding=bool(web_grounding),
                retrieved_at=retrieved_at,
            )
        )

    return tuple(citations), tuple(annotations)


def parse_sse_events(raw_stream: str | bytes | Iterable[str | bytes]) -> list[dict[str, Any]]:
    """Parse a `text/event-stream` response into normalized event dictionaries."""
    if isinstance(raw_stream, bytes):
        lines = raw_stream.decode("utf-8", errors="replace").splitlines()
    elif isinstance(raw_stream, str):
        lines = raw_stream.splitlines()
    else:
        chunks: list[str] = []
        for chunk in raw_stream:
            if isinstance(chunk, bytes):
                chunks.append(chunk.decode("utf-8", errors="replace"))
            else:
                chunks.append(str(chunk))
        lines = "".join(chunks).splitlines()

    events: list[dict[str, Any]] = []
    event_name = "message"
    event_id = ""
    data_lines: list[str] = []

    def _flush() -> None:
        nonlocal event_name, event_id, data_lines
        if not data_lines and not event_id and event_name == "message":
            return
        raw_data = "\n".join(data_lines)
        parsed_data: Any = raw_data
        done = raw_data.strip() == "[DONE]"
        if raw_data and not done:
            try:
                parsed_data = json.loads(raw_data)
            except ValueError:
                parsed_data = raw_data
        events.append(
            {
                "event": event_name,
                "id": event_id,
                "data": parsed_data,
                "done": done,
            }
        )
        event_name = "message"
        event_id = ""
        data_lines = []

    for line in lines:
        if line == "":
            _flush()
            continue
        if line.startswith(":"):
            continue
        field, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if field == "event":
            event_name = value.strip() or "message"
        elif field == "data":
            data_lines.append(value)
        elif field == "id":
            event_id = value.strip()

    _flush()
    return events


def _pick_assistant_message(payload: dict[str, Any]) -> dict[str, Any]:
    messages = payload.get("messages")
    if isinstance(messages, list):
        for msg in reversed(messages):
            if isinstance(msg, dict):
                role = str(msg.get("role") or msg.get("author") or "").strip().lower()
                if role in ("assistant", "copilot", ""):
                    return msg
        for msg in reversed(messages):
            if isinstance(msg, dict):
                return msg
    if isinstance(payload.get("message"), dict):
        return payload["message"]
    return payload


class MicrosoftCopilotClient:
    """Feature-gated beta preview client for Microsoft 365 Copilot Chat API."""

    def __init__(
        self,
        *,
        access_token: str = "",
        enabled: bool = False,
        api_version: str = API_VERSION,
        preview: bool = PREVIEW,
        tenant_profile: str = "",
        time_zone: str = "UTC",
        http_call: HttpCallable | None = None,
        stream_call: StreamCallable | None = None,
    ) -> None:
        if api_version != API_VERSION:
            raise CopilotError(f"Unsupported Copilot api_version {api_version!r}; expected {API_VERSION!r}.")
        if not preview:
            raise CopilotError("Copilot adapter requires explicit preview=True.")
        self._access_token = access_token
        self.enabled = bool(enabled)
        self.api_version = api_version
        self.preview = bool(preview)
        self.tenant_profile = _clean(tenant_profile, 120)
        self.time_zone = _clean(time_zone, 64) or "UTC"
        self._http_call = http_call or _default_http_call
        self._stream_call = stream_call

    def __repr__(self) -> str:
        return (
            f"MicrosoftCopilotClient(enabled={self.enabled!r}, api_version={self.api_version!r}, "
            f"preview={self.preview!r}, tenant_profile={self.tenant_profile!r})"
        )

    def _require_ready(self) -> None:
        if not self.enabled:
            raise CopilotDisabledError("Microsoft 365 Copilot beta preview is disabled.")
        if not isinstance(self._access_token, str) or not self._access_token.strip():
            raise CopilotError("Microsoft 365 Copilot access token is required.")

    def _headers(self, *, accept: str = "application/json") -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
            "Accept": accept,
        }

    def _turn_payload(
        self,
        prompt: str,
        *,
        web_grounding: bool = False,
        time_zone: str | None = None,
        additional_context: list[dict[str, Any]] | None = None,
    ) -> bytes:
        cleaned_prompt = prompt.strip()
        if not cleaned_prompt:
            raise CopilotError("Copilot prompt must be non-empty.")
        body: dict[str, Any] = {
            "message": {"text": cleaned_prompt},
            "locationHint": {"timeZone": _clean(time_zone or self.time_zone, 64) or "UTC"},
            "contextualResources": {"webContext": {"isWebEnabled": bool(web_grounding)}},
        }
        if additional_context:
            body["additionalContext"] = list(additional_context)
        return json.dumps(body, separators=(",", ":"), ensure_ascii=True).encode("utf-8")

    def _build_turn_result(
        self,
        *,
        conversation_id: str,
        turn_id: str,
        text: str,
        web_grounding: bool,
        citations: tuple[SourceAttribution, ...],
        annotations: tuple[dict[str, Any], ...],
        sensitivity_label: str,
        events: tuple[dict[str, Any], ...] = (),
        transform: str,
    ) -> CopilotTurnResult:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        sources = citations or (
            SourceAttribution(
                source_uri=f"https://graph.microsoft.com/beta/copilot/conversations/{conversation_id}",
                display_name="Microsoft 365 Copilot",
                source_system="microsoft_365_copilot",
                attribution_kind="conversation",
                sensitivity_label=sensitivity_label,
                tenant_profile=self.tenant_profile,
                web_grounding=bool(web_grounding),
                retrieved_at=datetime.now(timezone.utc).isoformat(),
            ),
        )
        provenance = ProvenanceRecord(
            item_id=f"copilot:{conversation_id}:{turn_id}",
            classification="corporate",
            trust="enterprise",
            sources=sources,
            transforms=(transform,),
            provider_id="m365_copilot",
            provider_session_id=conversation_id,
            content_digest=digest,
        )
        return CopilotTurnResult(
            conversation_id=conversation_id,
            turn_id=turn_id,
            text=text,
            web_grounding=bool(web_grounding),
            api_version=self.api_version,
            preview=self.preview,
            citations=citations,
            annotations=annotations,
            sensitivity_label=sensitivity_label,
            tenant_profile=self.tenant_profile,
            provenance=provenance,
            events=events,
        )

    def create_conversation(
        self,
        *,
        additional_context: list[dict[str, Any]] | None = None,
    ) -> CopilotConversation:
        """Create a multi-turn Copilot conversation via Graph beta."""
        self._require_ready()
        payload = {"additionalContext": list(additional_context)} if additional_context else {}
        status, _, body = self._http_call(
            COPILOT_BASE_URL,
            method="POST",
            headers=self._headers(),
            body=json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8"),
            allow_post=True,
        )
        if status < 200 or status >= 300:
            raise CopilotError(f"Copilot conversation create failed with HTTP {status}.")
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise CopilotError("Copilot conversation response was unreadable.") from None
        if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not data["id"].strip():
            raise CopilotError("Copilot conversation response did not contain an id.")
        return CopilotConversation(
            conversation_id=_clean(data["id"], 200),
            created_at=_clean(data.get("createdDateTime"), 80),
            api_version=self.api_version,
            preview=self.preview,
            tenant_profile=self.tenant_profile,
            sensitivity_label=_extract_sensitivity_label(data.get("sensitivityLabel")),
        )

    def chat(
        self,
        conversation_id: str,
        prompt: str,
        *,
        web_grounding: bool = False,
        time_zone: str | None = None,
        additional_context: list[dict[str, Any]] | None = None,
    ) -> CopilotTurnResult:
        """Execute a synchronous chat turn against an existing Copilot conversation."""
        self._require_ready()
        conv_id = _clean(conversation_id, 200)
        if not conv_id:
            raise CopilotError("conversation_id must be non-empty.")
        url = f"{COPILOT_BASE_URL}/{urllib.parse.quote(conv_id, safe='')}/chat"
        status, _, body = self._http_call(
            url,
            method="POST",
            headers=self._headers(),
            body=self._turn_payload(
                prompt,
                web_grounding=web_grounding,
                time_zone=time_zone,
                additional_context=additional_context,
            ),
            allow_post=True,
        )
        if status < 200 or status >= 300:
            raise CopilotError(f"Copilot chat failed with HTTP {status}.")
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise CopilotError("Copilot chat response was unreadable.") from None
        if not isinstance(data, dict):
            raise CopilotError("Copilot chat response was unreadable.")

        message = _pick_assistant_message(data)
        text = str(message.get("text") or data.get("text") or "").strip()
        turn_id = _clean(message.get("id") or data.get("turnId") or data.get("id") or "turn-1", 120)
        sensitivity_label = (
            _extract_sensitivity_label(message.get("sensitivityLabel"))
            or _extract_sensitivity_label(data.get("sensitivityLabel"))
        )
        retrieved_at = _clean(message.get("createdDateTime") or data.get("createdDateTime"), 80)
        if not retrieved_at:
            retrieved_at = datetime.now(timezone.utc).isoformat()
        citations, annotations = _build_sources(
            data,
            message=message,
            tenant_profile=self.tenant_profile,
            web_grounding=web_grounding,
            fallback_label=sensitivity_label,
            retrieved_at=retrieved_at,
        )
        return self._build_turn_result(
            conversation_id=conv_id,
            turn_id=turn_id,
            text=text,
            web_grounding=web_grounding,
            citations=citations,
            annotations=annotations,
            sensitivity_label=sensitivity_label,
            transform="m365.copilot.chat.beta",
        )

    def chat_stream(
        self,
        conversation_id: str,
        prompt: str,
        *,
        web_grounding: bool = False,
        time_zone: str | None = None,
        additional_context: list[dict[str, Any]] | None = None,
    ) -> CopilotTurnResult:
        """Execute a streaming SSE chat turn against an existing Copilot conversation."""
        self._require_ready()
        conv_id = _clean(conversation_id, 200)
        if not conv_id:
            raise CopilotError("conversation_id must be non-empty.")
        url = f"{COPILOT_BASE_URL}/{urllib.parse.quote(conv_id, safe='')}/chatOverStream"
        headers = self._headers(accept="text/event-stream")
        body_bytes = self._turn_payload(
            prompt,
            web_grounding=web_grounding,
            time_zone=time_zone,
            additional_context=additional_context,
        )
        if self._stream_call is not None:
            raw_stream = self._stream_call(url, method="POST", headers=headers, body=body_bytes)
        else:
            status, _, resp_body = self._http_call(
                url,
                method="POST",
                headers=headers,
                body=body_bytes,
                allow_post=True,
            )
            if status < 200 or status >= 300:
                raise CopilotError(f"Copilot stream failed with HTTP {status}.")
            raw_stream = resp_body

        events = parse_sse_events(raw_stream)
        text_parts: list[str] = []
        last_payload: dict[str, Any] = {}
        last_message: dict[str, Any] = {}
        collected_citations: list[SourceAttribution] = []
        collected_annotations: list[dict[str, Any]] = []
        seen_citations: set[tuple[str, str, str]] = set()
        sensitivity_label = ""
        turn_id = "stream-1"
        retrieved_at = datetime.now(timezone.utc).isoformat()

        for evt in events:
            if evt.get("done"):
                continue
            data = evt.get("data")
            if isinstance(data, dict):
                last_payload = data
                msg = _pick_assistant_message(data)
                last_message = msg
                delta = data.get("delta")
                if isinstance(delta, str):
                    text_parts.append(delta)
                elif isinstance(delta, dict) and isinstance(delta.get("text"), str):
                    text_parts.append(delta["text"])
                elif isinstance(msg.get("text"), str) and not text_parts:
                    # Handle snapshots if a chunk contains accumulated text rather than delta.
                    text_parts = [msg["text"]]
                elif isinstance(msg.get("text"), str) and evt.get("event") in ("done", "completed", "final"):
                    text_parts = [msg["text"]]
                if msg.get("id") or data.get("turnId") or data.get("id"):
                    turn_id = _clean(msg.get("id") or data.get("turnId") or data.get("id"), 120) or turn_id
                lbl = (
                    _extract_sensitivity_label(msg.get("sensitivityLabel"))
                    or _extract_sensitivity_label(data.get("sensitivityLabel"))
                )
                if lbl:
                    sensitivity_label = lbl
                cits, anns = _build_sources(
                    data,
                    message=msg,
                    tenant_profile=self.tenant_profile,
                    web_grounding=web_grounding,
                    fallback_label=sensitivity_label,
                    retrieved_at=retrieved_at,
                )
                for cit in cits:
                    k = (cit.source_uri, cit.display_name, cit.source_system)
                    if k not in seen_citations:
                        seen_citations.add(k)
                        collected_citations.append(cit)
                collected_annotations.extend(anns)
            elif isinstance(data, str) and data:
                text_parts.append(data)

        final_text = "".join(text_parts).strip()
        if not final_text and isinstance(last_message.get("text"), str):
            final_text = last_message["text"].strip()
        elif not final_text and isinstance(last_payload.get("text"), str):
            final_text = last_payload["text"].strip()

        return self._build_turn_result(
            conversation_id=conv_id,
            turn_id=turn_id,
            text=final_text,
            web_grounding=web_grounding,
            citations=tuple(collected_citations),
            annotations=tuple(collected_annotations),
            sensitivity_label=sensitivity_label,
            events=tuple(events),
            transform="m365.copilot.chat_stream.beta",
        )

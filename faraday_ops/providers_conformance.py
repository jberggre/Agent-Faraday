"""Shared provider capability, auth, event, and conformance contracts."""
from __future__ import annotations

import contextlib
import json
import queue
import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .safety.approvals import canonical_action_digest, verify_approval_digest

REDACTED = "[redacted]"
MAX_LINE_BYTES = 2_000_000
MAX_TEXT_CHARS = 200_000
STDERR_TAIL = 4_000
STREAM_EOF = object()

VALID_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "run.started",
        "message.delta",
        "message.completed",
        "tool.requested",
        "approval.requested",
        "approval.decided",
        "source.attributed",
        "usage.updated",
        "run.cancelled",
        "run.failed",
        "run.completed",
    }
)

CONFORMANCE_SCENARIOS: tuple[str, ...] = (
    "basic",
    "unauthenticated",
    "malformed",
    "approval",
    "cancel",
    "timeout",
    "crash",
    "resume",
    "usage",
    "redaction",
)

_BEARER_RE = re.compile(r"(?i)\b(authorization\s*[:=]\s*bearer|bearer)\s+[A-Za-z0-9._\-/+]{8,}")
_ASSIGNED_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|oauth[_-]?token|secret|passw(?:or)?d|x-api-key)"
    r"(\s*[:=]\s*[\"']?)([^\s\"',;}{]{6,})([\"']?)"
)
_PREFIXED_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|xai-[A-Za-z0-9_-]{12,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16})\b"
)


def redact_sensitive(text: str, extra_secrets: Sequence[str] = ()) -> str:
    """Scrub secret values and credential patterns from provider output or diagnostics."""
    if not text:
        return ""
    cleaned = str(text)
    for secret in sorted((str(s) for s in extra_secrets if s), key=len, reverse=True):
        if len(secret) >= 4:
            cleaned = cleaned.replace(secret, REDACTED)
    cleaned = _BEARER_RE.sub(lambda m: f"{m.group(1)} {REDACTED}", cleaned)
    cleaned = _ASSIGNED_SECRET_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}{m.group(4)}",
        cleaned,
    )
    cleaned = _PREFIXED_TOKEN_RE.sub(REDACTED, cleaned)
    return cleaned


def redact_mapping(value: Any, extra_secrets: Sequence[str] = ()) -> Any:
    """Recursively redact strings inside dicts, lists, and tuples."""
    if isinstance(value, str):
        return redact_sensitive(value, extra_secrets)
    if isinstance(value, dict):
        return {k: redact_mapping(v, extra_secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_mapping(item, extra_secrets) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_mapping(item, extra_secrets) for item in value)
    return value


class StreamTail:
    """Thread-safe bounded tail buffer for child stderr diagnostics."""

    def __init__(self, limit: int = STDERR_TAIL) -> None:
        self.limit = limit
        self.data = bytearray()
        self.lock = threading.Lock()

    def add(self, chunk: bytes) -> None:
        with self.lock:
            self.data.extend(chunk)
            if len(self.data) > self.limit:
                del self.data[: len(self.data) - self.limit]

    def text(self) -> str:
        with self.lock:
            return bytes(self.data).decode("utf-8", errors="replace").strip()


def drain_stream(stream: object, tail: StreamTail) -> None:
    """Drain *stream* into *tail* until EOF."""
    try:
        while True:
            chunk = stream.read(4096)  # type: ignore[attr-defined]
            if not chunk:
                return
            tail.add(chunk)
    except (OSError, ValueError):
        return


def read_ndjson_lines(
    stream: object,
    lines: queue.Queue[Any],
    *,
    max_bytes: int = MAX_LINE_BYTES,
    error_factory: Callable[[str], Exception] = RuntimeError,
) -> None:
    """Read newline-delimited UTF-8 lines into *lines*, enforcing *max_bytes*."""
    try:
        while True:
            raw = stream.readline(max_bytes + 1)  # type: ignore[attr-defined]
            if not raw:
                lines.put(STREAM_EOF)
                return
            data = raw[:-1] if raw.endswith(b"\n") else raw
            if len(data) > max_bytes:
                lines.put(error_factory(f"provider sent a line over {max_bytes} bytes"))
                return
            lines.put(data.decode("utf-8", errors="replace"))
    except (OSError, ValueError):
        lines.put(STREAM_EOF)


def safe_close_stream(stream: object) -> None:
    """Close *stream* ignoring already-closed or OS pipe errors."""
    if stream is None:
        return
    with contextlib.suppress(OSError, ValueError):
        stream.close()  # type: ignore[attr-defined]


class EventCollector:
    """Collects redacted, monotonically sequenced ``NormalizedEvent`` records."""

    def __init__(
        self,
        run_id: str,
        secrets: Sequence[str] = (),
        on_event: Callable[[NormalizedEvent], None] | None = None,
    ) -> None:
        self.run_id = run_id
        self.secrets = tuple(secrets)
        self.on_event = on_event
        self.events: list[NormalizedEvent] = []
        self.seq = 0
        self.session_id = ""

    def emit(self, event_type: str, **fields: Any) -> NormalizedEvent:
        self.seq += 1
        if "text" in fields:
            fields["text"] = redact_sensitive(str(fields["text"]), self.secrets)
        if "error" in fields:
            fields["error"] = redact_sensitive(str(fields["error"]), self.secrets)
        if "tool_input" in fields:
            fields["tool_input"] = redact_mapping(fields["tool_input"], self.secrets)
        if "data" in fields:
            fields["data"] = redact_mapping(fields["data"], self.secrets)
        ev = NormalizedEvent(
            type=event_type,
            run_id=self.run_id,
            session_id=self.session_id,
            seq=self.seq,
            **fields,
        )
        self.events.append(ev)
        if self.on_event is not None:
            self.on_event(ev)
        return ev


def evaluate_approval(
    approval_fn: Callable[[dict[str, Any]], Any] | None,
    *,
    provider: str,
    tool_name: str,
    tool_input: dict[str, Any],
    approval_id: str,
    cwd: Path | str,
    action_kind: str = "tool_use",
    recipients: Sequence[str] = (),
    content: str = "",
    summary: str = "",
    command: str = "",
    destination: str = "",
) -> tuple[bool, str, str, dict[str, Any]]:
    """Evaluate a tool/action approval fail-closed with ``canonical_action_digest`` binding."""
    proposed: dict[str, Any] = {
        "action_kind": action_kind or "tool_use",
        "recipients": list(recipients),
        "content": content or command or json.dumps(tool_input, sort_keys=True),
        "summary": summary or tool_name or "tool_use",
        "command": command or str(tool_input.get("command") or ""),
        "cwd": str(cwd),
        "destination": destination,
        "provider": provider,
    }
    digest = canonical_action_digest(proposed)
    if approval_fn is None:
        return False, digest, "fail_closed", proposed

    payload = {
        "approval_id": approval_id,
        "tool_name": tool_name,
        "tool_input": tool_input,
        "proposed": proposed,
        "action_digest": digest,
        "card": {"action_digest": digest, **proposed},
    }
    try:
        reply = approval_fn(payload)
    except Exception:  # noqa: BLE001 - fail closed on approval bridge error
        return False, digest, "approval_error", proposed

    if isinstance(reply, bool):
        return reply, digest, ("allow" if reply else "deny"), proposed
    if isinstance(reply, str):
        allowed = reply.strip().lower() in ("allow", "approve", "approved", "accept")
        return allowed, digest, ("allow" if allowed else "deny"), proposed
    if isinstance(reply, dict):
        want_allow = bool(
            reply.get("allowed")
            or str(reply.get("decision") or "").strip().lower()
            in ("allow", "approve", "approved", "accept")
        )
        supplied_digest = reply.get("action_digest") or reply.get("approved_digest")
        card = reply.get("card")
        if supplied_digest is not None:
            digest_ok = verify_approval_digest({"action_digest": str(supplied_digest)}, proposed)
        elif isinstance(card, dict):
            digest_ok = verify_approval_digest(card, proposed)
        else:
            digest_ok = True
        allowed = want_allow and digest_ok
        reason = "digest_mismatch" if (want_allow and not digest_ok) else ("allow" if allowed else "deny")
        return allowed, digest, reason, proposed
    return False, digest, "fail_closed", proposed


@dataclass(frozen=True)
class CapabilityManifest:
    """Capabilities declared by a provider adapter or model client."""

    provider: str
    display_name: str = ""
    streaming: bool = True
    resume: bool = True
    approvals: bool = True
    cancellation: bool = True
    usage_reporting: bool = True
    tool_calls: bool = True
    structured_output: bool = True
    profiles: tuple[str, ...] = ()
    transport: str = "stdio"
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "display_name": self.display_name or self.provider,
            "streaming": self.streaming,
            "resume": self.resume,
            "approvals": self.approvals,
            "cancellation": self.cancellation,
            "usage_reporting": self.usage_reporting,
            "tool_calls": self.tool_calls,
            "structured_output": self.structured_output,
            "profiles": list(self.profiles),
            "transport": self.transport,
            "extra": dict(self.extra),
        }


@dataclass(frozen=True)
class AuthStatus:
    """Non-secret authentication status for a provider profile."""

    authenticated: bool
    profile: str = ""
    method: str = ""
    detail: str = ""
    error: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "detail", redact_sensitive(self.detail))
        object.__setattr__(self, "error", redact_sensitive(self.error))

    def to_dict(self) -> dict[str, Any]:
        return {
            "authenticated": self.authenticated,
            "profile": self.profile,
            "method": self.method,
            "detail": self.detail,
            "error": self.error,
        }


@dataclass(frozen=True)
class NormalizedEvent:
    """One normalized lifecycle, stream, tool, approval, attribution, or usage event."""

    type: str
    run_id: str = ""
    session_id: str = ""
    seq: int = 0
    text: str = ""
    tool_name: str = ""
    tool_call_id: str = ""
    tool_input: dict[str, Any] = field(default_factory=dict)
    approval_id: str = ""
    action_digest: str = ""
    decision: str = ""
    sources: tuple[dict[str, Any], ...] = ()
    usage: dict[str, int] = field(default_factory=dict)
    error: str = ""
    raw_type: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.type not in VALID_EVENT_TYPES:
            raise ValueError(f"invalid NormalizedEvent type: {self.type!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "seq": self.seq,
            "text": self.text,
            "tool_name": self.tool_name,
            "tool_call_id": self.tool_call_id,
            "tool_input": dict(self.tool_input),
            "approval_id": self.approval_id,
            "action_digest": self.action_digest,
            "decision": self.decision,
            "sources": list(self.sources),
            "usage": dict(self.usage),
            "error": self.error,
            "raw_type": self.raw_type,
            "data": dict(self.data),
        }


@dataclass(frozen=True)
class ProviderRunResult:
    """Normalized summary of one provider execution."""

    ok: bool
    provider: str
    profile: str = ""
    run_id: str = ""
    session_id: str = ""
    text: str = ""
    stop_reason: str = ""
    events: tuple[NormalizedEvent, ...] = ()
    tools: tuple[str, ...] = ()
    refused: tuple[str, ...] = ()
    usage: dict[str, int] = field(default_factory=dict)
    sources: tuple[dict[str, Any], ...] = ()
    error: str = ""
    exit_code: int | None = None
    timed_out: bool = False
    cancelled: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "provider": self.provider,
            "profile": self.profile,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "text": self.text,
            "stop_reason": self.stop_reason,
            "events": [ev.to_dict() for ev in self.events],
            "tools": list(self.tools),
            "refused": list(self.refused),
            "usage": dict(self.usage),
            "sources": list(self.sources),
            "error": self.error,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "cancelled": self.cancelled,
        }


@runtime_checkable
class AdapterProtocol(Protocol):
    """Protocol implemented by all stateful execution provider adapters."""

    def probe(self) -> CapabilityManifest: ...

    def auth_status(self) -> AuthStatus: ...

    def start_and_run(
        self,
        prompt: str,
        cwd: Path | str,
        *,
        session_id: str | None = None,
        timeout_s: float = 300.0,
        cancel: threading.Event | None = None,
        on_event: Callable[[NormalizedEvent], None] | None = None,
        approval_fn: Callable[[dict[str, Any]], Any] | None = None,
        **kwargs: Any,
    ) -> ProviderRunResult: ...


AgentProtocol = AdapterProtocol


@dataclass(frozen=True)
class ConformanceReport:
    """Result returned by ``run_conformance_suite``."""

    provider: str
    passed: bool
    checks: tuple[str, ...]
    details: dict[str, str] = field(default_factory=dict)


def _assert_valid_events(events: Sequence[NormalizedEvent]) -> None:
    seqs = [ev.seq for ev in events]
    assert seqs == sorted(seqs), f"event sequence numbers must be non-decreasing: {seqs}"
    for ev in events:
        assert isinstance(ev, NormalizedEvent)
        assert ev.type in VALID_EVENT_TYPES


def run_conformance_suite(
    make_adapter: Callable[[str], AdapterProtocol],
    *,
    cwd: Path | str = ".",
    secret_marker: str = "",
) -> ConformanceReport:
    """Exercise the shared provider adapter contract across all conformance scenarios."""
    work_dir = Path(cwd)
    checks: list[str] = []
    details: dict[str, str] = {}

    # 1. Probe and authenticated status
    basic_adapter = make_adapter("basic")
    assert isinstance(basic_adapter, AdapterProtocol)
    manifest = basic_adapter.probe()
    assert isinstance(manifest, CapabilityManifest)
    assert manifest.provider
    auth_ok = basic_adapter.auth_status()
    assert isinstance(auth_ok, AuthStatus)
    assert auth_ok.authenticated is True
    checks.append("probe_and_auth_ready")
    details["probe_and_auth_ready"] = manifest.provider

    # 1b. Unauthenticated status
    unauth_adapter = make_adapter("unauthenticated")
    auth_bad = unauth_adapter.auth_status()
    assert isinstance(auth_bad, AuthStatus)
    assert auth_bad.authenticated is False
    checks.append("auth_unauthenticated")

    # 2. Start / stream / collect
    streamed: list[NormalizedEvent] = []
    basic_res = basic_adapter.start_and_run("hello", work_dir, on_event=streamed.append)
    assert isinstance(basic_res, ProviderRunResult)
    assert basic_res.ok is True
    assert basic_res.text.strip() != ""
    assert basic_res.session_id
    assert tuple(streamed) == basic_res.events
    _assert_valid_events(basic_res.events)
    event_types = [ev.type for ev in basic_res.events]
    assert "run.started" in event_types
    assert "message.delta" in event_types
    assert "run.completed" in event_types
    checks.append("start_stream_collect")

    # 3. Malformed events tolerated without crashing valid output
    malformed_res = make_adapter("malformed").start_and_run("hello", work_dir)
    assert malformed_res.ok is True
    assert malformed_res.text.strip() != ""
    _assert_valid_events(malformed_res.events)
    checks.append("malformed_events")

    # 4. Approval request: fail-closed when missing, deny when rejected, allow when approved
    approval_adapter = make_adapter("approval")
    fail_closed_res = approval_adapter.start_and_run("approve", work_dir, approval_fn=None)
    assert any(ev.type == "approval.requested" for ev in fail_closed_res.events)
    assert any(
        ev.type == "approval.decided" and ev.decision == "deny"
        for ev in fail_closed_res.events
    )
    assert len(fail_closed_res.refused) >= 1

    deny_res = approval_adapter.start_and_run(
        "approve", work_dir, approval_fn=lambda _req: False
    )
    assert any(
        ev.type == "approval.decided" and ev.decision == "deny" for ev in deny_res.events
    )
    assert len(deny_res.refused) >= 1

    seen_digests: list[str] = []

    def _allow(req: dict[str, Any]) -> dict[str, Any]:
        digest = str(req.get("action_digest") or "")
        seen_digests.append(digest)
        return {"allowed": True, "action_digest": digest}

    allow_res = approval_adapter.start_and_run("approve", work_dir, approval_fn=_allow)
    assert allow_res.ok is True
    assert allow_res.refused == ()
    assert any(
        ev.type == "approval.decided" and ev.decision == "allow"
        for ev in allow_res.events
    )
    assert all(d for d in seen_digests)
    checks.append("approval_bridge")

    # 5. Cancellation stops child cleanly and emits run.cancelled
    cancel_event = threading.Event()

    def _cancel_on_start(ev: NormalizedEvent) -> None:
        if ev.type == "run.started":
            cancel_event.set()

    cancel_res = make_adapter("cancel").start_and_run(
        "wait",
        work_dir,
        timeout_s=10.0,
        cancel=cancel_event,
        on_event=_cancel_on_start,
    )
    assert cancel_res.ok is False
    assert cancel_res.cancelled is True
    assert any(ev.type == "run.cancelled" for ev in cancel_res.events)
    checks.append("cancellation")

    # 6. Timeout kills child and reports timed_out
    timeout_res = make_adapter("timeout").start_and_run("hang", work_dir, timeout_s=0.3)
    assert timeout_res.ok is False
    assert timeout_res.timed_out is True
    assert any(ev.type == "run.failed" for ev in timeout_res.events)
    checks.append("timeout")

    # 7. Crash reports run.failed and captures diagnostic error
    crash_res = make_adapter("crash").start_and_run("boom", work_dir)
    assert crash_res.ok is False
    assert crash_res.error
    assert any(ev.type == "run.failed" for ev in crash_res.events)
    checks.append("crash")

    # 8. Resume preserves session and missing session fails without silent fallback
    resume_adapter = make_adapter("resume")
    resumed = resume_adapter.start_and_run(
        "continue", work_dir, session_id="prev-session"
    )
    assert resumed.ok is True
    assert resumed.session_id == "prev-session"
    missing = resume_adapter.start_and_run(
        "continue", work_dir, session_id="missing-session"
    )
    assert missing.ok is False
    assert any(ev.type == "run.failed" for ev in missing.events)
    checks.append("resume_and_missing_session")

    # 9. Usage reporting
    usage_res = make_adapter("usage").start_and_run("usage", work_dir)
    assert usage_res.ok is True
    assert any(ev.type == "usage.updated" for ev in usage_res.events)
    assert any(isinstance(v, int) and v > 0 for v in usage_res.usage.values())
    checks.append("usage_reporting")

    # 10. Redaction of secrets in events and outputs
    redaction_res = make_adapter("redaction").start_and_run("redact", work_dir)
    combined = "\n".join(
        [
            redaction_res.text,
            redaction_res.error,
            *(ev.text for ev in redaction_res.events),
            *(ev.error for ev in redaction_res.events),
        ]
    )
    assert REDACTED in combined
    if secret_marker:
        assert secret_marker not in combined
    checks.append("redaction")

    return ConformanceReport(
        provider=manifest.provider,
        passed=True,
        checks=tuple(checks),
        details=details,
    )

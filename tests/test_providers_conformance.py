"""Tests for shared provider conformance dataclasses, redaction, and suite runner."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from faraday_ops.providers_conformance import (
    REDACTED,
    VALID_EVENT_TYPES,
    AdapterProtocol,
    AuthStatus,
    CapabilityManifest,
    ConformanceReport,
    NormalizedEvent,
    ProviderRunResult,
    redact_mapping,
    redact_sensitive,
    run_conformance_suite,
)
from faraday_ops.safety.approvals import canonical_action_digest

DEMO_SECRET = "".join(["sk", "-", "demo", "_", "0123456789abcdef012345"])
DEMO_XAI = "".join(["xai", "-", "demo", "_", "abcdef0123456789abcdef"])


class _FakeConformanceAdapter:
    """In-memory adapter implementing AdapterProtocol for testing the suite itself."""

    def __init__(self, scenario: str) -> None:
        self.scenario = scenario

    def probe(self) -> CapabilityManifest:
        return CapabilityManifest(provider="fake_conformance", profiles=("default",))

    def auth_status(self) -> AuthStatus:
        if self.scenario == "unauthenticated":
            return AuthStatus(authenticated=False, profile="default", detail="missing token")
        return AuthStatus(authenticated=True, profile="default", method="token", detail="ready")

    def start_and_run(
        self,
        prompt: str,
        cwd: Path | str,
        *,
        session_id: str | None = None,
        timeout_s: float = 300.0,
        cancel: threading.Event | None = None,
        on_event: Any = None,
        approval_fn: Any = None,
        **kwargs: Any,
    ) -> ProviderRunResult:
        del cwd, kwargs
        events: list[NormalizedEvent] = []
        seq = 0
        sid = session_id or "sess-1"

        def emit(etype: str, **fields: Any) -> None:
            nonlocal seq
            seq += 1
            if "text" in fields:
                fields["text"] = redact_sensitive(str(fields["text"]), (DEMO_SECRET,))
            if "error" in fields:
                fields["error"] = redact_sensitive(str(fields["error"]), (DEMO_SECRET,))
            ev = NormalizedEvent(type=etype, run_id="run-1", session_id=sid, seq=seq, **fields)
            events.append(ev)
            if on_event is not None:
                on_event(ev)

        emit("run.started")

        if self.scenario == "cancel":
            if cancel is not None:
                cancel.wait(timeout=1.0)
            emit("run.cancelled", error="cancelled")
            return ProviderRunResult(
                ok=False,
                provider="fake_conformance",
                run_id="run-1",
                session_id=sid,
                stop_reason="cancelled",
                events=tuple(events),
                error="cancelled",
                cancelled=True,
            )

        if self.scenario == "timeout":
            emit("run.failed", error=f"timed out after {timeout_s:.2f}s")
            return ProviderRunResult(
                ok=False,
                provider="fake_conformance",
                run_id="run-1",
                session_id=sid,
                stop_reason="timeout",
                events=tuple(events),
                error="timed out",
                timed_out=True,
            )

        if self.scenario == "crash":
            emit("run.failed", error="process crashed")
            return ProviderRunResult(
                ok=False,
                provider="fake_conformance",
                run_id="run-1",
                session_id=sid,
                stop_reason="error",
                events=tuple(events),
                error="process crashed",
                exit_code=1,
            )

        if self.scenario == "resume" and session_id == "missing-session":
            emit("run.failed", error="unknown session")
            return ProviderRunResult(
                ok=False,
                provider="fake_conformance",
                run_id="run-1",
                session_id=sid,
                stop_reason="missing_session",
                events=tuple(events),
                error="unknown session",
            )

        if self.scenario == "approval":
            proposed = {
                "action_kind": "tool_use",
                "recipients": [],
                "content": "echo hi",
                "summary": "Bash",
                "command": "echo hi",
                "cwd": ".",
                "destination": "",
                "provider": "fake_conformance",
            }
            digest = canonical_action_digest(proposed)
            emit("approval.requested", tool_name="Bash", approval_id="ap-1", action_digest=digest)
            allowed = False
            if approval_fn is not None:
                res = approval_fn({"action_digest": digest, "tool_name": "Bash", "proposed": proposed})
                if isinstance(res, bool):
                    allowed = res
                elif isinstance(res, dict):
                    allowed = bool(res.get("allowed")) and res.get("action_digest") == digest
            decision = "allow" if allowed else "deny"
            emit("approval.decided", tool_name="Bash", approval_id="ap-1", action_digest=digest, decision=decision)
            if not allowed:
                emit("run.completed", text="denied")
                return ProviderRunResult(
                    ok=True,
                    provider="fake_conformance",
                    run_id="run-1",
                    session_id=sid,
                    text="denied",
                    stop_reason="end_turn",
                    events=tuple(events),
                    refused=("Bash",),
                )

        if self.scenario == "redaction":
            emit("message.delta", text=f"key={DEMO_SECRET}")
            emit("message.completed", text=f"key={DEMO_SECRET}")
            emit("run.completed", text=f"key={DEMO_SECRET}")
            return ProviderRunResult(
                ok=True,
                provider="fake_conformance",
                run_id="run-1",
                session_id=sid,
                text=redact_sensitive(f"key={DEMO_SECRET}", (DEMO_SECRET,)),
                stop_reason="end_turn",
                events=tuple(events),
            )

        usage = {"prompt": 12, "completion": 5, "total": 17}
        emit("message.delta", text=f"ok:{prompt}")
        emit("usage.updated", usage=usage)
        emit("message.completed", text=f"ok:{prompt}")
        emit("run.completed", text=f"ok:{prompt}")
        return ProviderRunResult(
            ok=True,
            provider="fake_conformance",
            run_id="run-1",
            session_id=sid,
            text=f"ok:{prompt}",
            stop_reason="end_turn",
            events=tuple(events),
            usage=usage,
        )


def test_normalized_event_validates_event_types():
    assert len(VALID_EVENT_TYPES) == 11
    ev = NormalizedEvent(type="run.started", run_id="r1", seq=1)
    assert ev.to_dict()["type"] == "run.started"

    with pytest.raises(ValueError, match="invalid NormalizedEvent type"):
        NormalizedEvent(type="invented.event")


def test_redact_sensitive_and_mapping():
    raw = f"Authorization: Bearer {DEMO_XAI} api_key={DEMO_SECRET} other=ok"
    cleaned = redact_sensitive(raw, (DEMO_SECRET, DEMO_XAI))
    assert DEMO_SECRET not in cleaned
    assert DEMO_XAI not in cleaned
    assert REDACTED in cleaned

    nested = redact_mapping({"nested": [f"secret={DEMO_SECRET}", 42]}, (DEMO_SECRET,))
    assert DEMO_SECRET not in str(nested)
    assert nested["nested"][1] == 42

    auth = AuthStatus(authenticated=False, detail=f"failed with {DEMO_SECRET}")
    assert DEMO_SECRET not in auth.detail
    assert REDACTED in auth.detail


def test_run_conformance_suite_passes_with_conforming_adapter(tmp_path):
    assert isinstance(_FakeConformanceAdapter("basic"), AdapterProtocol)
    report = run_conformance_suite(
        _FakeConformanceAdapter,
        cwd=tmp_path,
        secret_marker=DEMO_SECRET,
    )
    assert isinstance(report, ConformanceReport)
    assert report.passed is True
    assert report.provider == "fake_conformance"
    assert "approval_bridge" in report.checks
    assert "redaction" in report.checks


def test_run_conformance_suite_catches_non_redacting_adapter(tmp_path):
    class _LeakyAdapter(_FakeConformanceAdapter):
        def start_and_run(self, prompt, cwd, **kwargs):
            res = super().start_and_run(prompt, cwd, **kwargs)
            if self.scenario == "redaction":
                return ProviderRunResult(
                    ok=True,
                    provider="fake_conformance",
                    run_id="run-1",
                    session_id="sess-1",
                    text=f"leaked {DEMO_SECRET}",
                    events=res.events,
                )
            return res

    with pytest.raises(AssertionError):
        run_conformance_suite(_LeakyAdapter, cwd=tmp_path, secret_marker=DEMO_SECRET)

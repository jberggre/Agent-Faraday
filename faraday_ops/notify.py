"""Alert delivery.

Telegram is the delivery channel; the routing rules come from SOUL.md:
infrastructure problems are the Nebula persona's business, household and
shop summaries belong to the family persona, and an alert that fires every minute is
the same as no alert.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, ClassVar, Protocol

from .health import Finding, Severity, worst
from .persona_names import canonical_persona

TELEGRAM_TOKEN_ENV = "FARADAY_TELEGRAM_TOKEN"
TELEGRAM_CHAT_ENV = "FARADAY_TELEGRAM_CHAT_ID"
# 429 and 5xx mean Telegram did not accept the message, so a retry cannot
# duplicate it. A dropped connection is ambiguous and is raised immediately.
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_SEND_ATTEMPTS = 3
MAX_RETRY_SLEEP_S = 10.0


def retry_after(
    exc: urllib.error.HTTPError, *, cap: float = MAX_RETRY_SLEEP_S
) -> float:
    """Seconds Telegram asked us to wait, from the body or the header.

    The one implementation both callers share. The cap is the caller's because
    their budgets differ: a person is waiting for an alert, so the sender waits
    at most `MAX_RETRY_SLEEP_S`; a 429 on the inbox can be worth a minute of
    quiet for the poller (`gateway.MAX_RETRY_AFTER_S`).
    """
    try:
        body = json.loads(exc.read().decode("utf-8"))
        value = (body.get("parameters") or {}).get("retry_after")
        if value is not None:
            return min(float(value), cap)
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    header = exc.headers.get("Retry-After") if exc.headers else None
    try:
        return min(float(header), cap) if header else 1.0
    except (TypeError, ValueError):
        return 1.0


class NotifyError(RuntimeError):
    """Delivery failed. Callers decide whether that is fatal."""


class Notifier(Protocol):
    # False means the message went nowhere a human can read: a caller that prints
    # "sent" for this notifier is lying to itself. Defaults to True for any
    # notifier that did not opt out, so third-party channels keep working.
    delivers: bool

    def send(self, text: str) -> None: ...


@dataclass
class RecordingNotifier:
    """Captures messages instead of sending them. Used by tests and --dry-run."""

    delivers: ClassVar[bool] = False
    messages: list[str] | None = None

    def __post_init__(self) -> None:
        if self.messages is None:
            self.messages = []

    def send(self, text: str) -> None:
        assert self.messages is not None
        self.messages.append(text)


def _record_sent(text: str) -> None:
    """Keep what was sent, so the owner can later ask Faraday about it. A log failure never stops a message."""
    with contextlib.suppress(Exception):
        from . import config as config_mod
        from . import journal as journal_mod

        path = config_mod.data_dir(config_mod.load()) / "telegram_sent.jsonl"
        line = json.dumps({"at": datetime.now(UTC).isoformat(timespec="seconds"), "text": str(text)[:4000]})
        journal_mod.append_line(path, line + "\n", max_bytes=2_000_000)


class TelegramNotifier:
    """Minimal Telegram Bot API client using only the standard library."""

    delivers = True
    api_template = "https://api.telegram.org/bot{token}/sendMessage"

    def __init__(self, token: str, chat_id: str, *, timeout: float = 10.0) -> None:
        if not token or not chat_id:
            raise NotifyError("telegram token and chat id are both required")
        self._token = token
        self.chat_id = chat_id
        self.timeout = timeout
        # The API response is kept for delivery evidence. It is never logged
        # automatically because it contains the bot's chat metadata.
        self.last_response: dict[str, Any] | None = None

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None) -> TelegramNotifier:
        env = environ if environ is not None else os.environ
        token = env.get(TELEGRAM_TOKEN_ENV, "")
        chat_id = env.get(TELEGRAM_CHAT_ENV, "")
        if not token or not chat_id:
            raise NotifyError(
                f"{TELEGRAM_TOKEN_ENV} and {TELEGRAM_CHAT_ENV} must both be set to send alerts"
            )
        return cls(token, chat_id)

    @property
    def endpoint(self) -> str:
        return self.api_template.format(token=self._token)

    def send(
        self,
        text: str,
        *,
        explicit_sensitive_ok: bool = False,
        cfg: dict[str, Any] | None = None,
    ) -> None:
        # Outbound content guard — block before any HTTP request.
        from .safety.outbound_guard import enforce_outbound_guard

        enforce_outbound_guard(
            text,
            channel="telegram",
            explicit_sensitive_ok=explicit_sensitive_ok,
            cfg=cfg,
        )

        payload = urllib.parse.urlencode(
            {
                "chat_id": self.chat_id,
                "text": text,
                "disable_web_page_preview": "true",
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            self.endpoint,
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        body: Any = None
        for attempt in range(MAX_SEND_ATTEMPTS):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    body = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                if exc.code not in RETRYABLE_STATUS or attempt + 1 >= MAX_SEND_ATTEMPTS:
                    raise NotifyError(f"telegram send failed: {exc}") from exc
                time.sleep(retry_after(exc))
            except urllib.error.URLError as exc:
                raise NotifyError(f"telegram send failed: {exc}") from exc
            except json.JSONDecodeError as exc:
                raise NotifyError(f"telegram returned a non-JSON body: {exc}") from exc
        if body is None:  # pragma: no cover - the loop either breaks or raises
            raise NotifyError("telegram send failed: no response")
        if not isinstance(body, dict):
            raise NotifyError("telegram returned a non-object body")
        self.last_response = body
        if not body.get("ok"):
            raise NotifyError(f"telegram rejected the message: {body.get('description', body)}")
        _record_sent(text)

    @property
    def last_message_id(self) -> int | None:
        """The Telegram message id from the last accepted send, when present."""
        result = (self.last_response or {}).get("result")
        if not isinstance(result, dict):
            return None
        value = result.get("message_id")
        return value if isinstance(value, int) else None


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------
_PERSONA_LABEL = {"nebula": "Faraday", "sparky": "Sparky"}


def format_report(findings: Iterable[Finding], *, persona: str = "nebula") -> str:
    """Human-readable alert. Healthy findings are omitted: silence means fine."""
    persona = canonical_persona(persona)
    findings = list(findings)
    severity = worst([f.severity for f in findings])
    if severity is Severity.OK and not any(not f.ok for f in findings):
        return f"{_PERSONA_LABEL.get(persona, persona)}: all checks healthy."

    header = "CRITICAL" if severity is Severity.CRITICAL else "WARNING"
    lines = [f"{_PERSONA_LABEL.get(persona, persona)} — {header}"]
    for finding in findings:
        if finding.ok:
            continue
        marker = "!!" if finding.severity is Severity.CRITICAL else "!"
        lines.append(f"{marker} {finding.check}: {finding.detail}")
    healthy = sum(1 for f in findings if f.ok)
    if healthy:
        lines.append(f"({healthy} other check(s) passing)")
    return "\n".join(lines)


@dataclass(frozen=True)
class DispatchResult:
    sent: bool
    severity: Severity
    reason: str
    text: str


class AlertDispatcher:
    """Severity gate plus a dedupe window so one broken thing is one message."""

    def __init__(
        self,
        notifier: Notifier,
        *,
        persona: str = "nebula",
        min_severity: Severity = Severity.WARN,
        dedupe_window_s: float = 1800.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.notifier = notifier
        self.persona = persona
        self.min_severity = min_severity
        self.dedupe_window_s = dedupe_window_s
        self._clock = clock
        self._last_sent: dict[str, float] = {}

    def _fingerprint(self, findings: Iterable[Finding]) -> str:
        pairs = sorted(f"{f.check}|{f.severity.value}" for f in findings if not f.ok)
        return hashlib.sha256("\n".join(pairs).encode("utf-8")).hexdigest()

    def dispatch(self, findings: Iterable[Finding]) -> DispatchResult:
        findings = list(findings)
        severity = worst([f.severity for f in findings])
        if severity.rank < self.min_severity.rank:
            return DispatchResult(False, severity, "below_min_severity", "")

        text = format_report(findings, persona=self.persona)
        fingerprint = self._fingerprint(findings)
        now = self._clock()
        previous = self._last_sent.get(fingerprint)
        if previous is not None and (now - previous) < self.dedupe_window_s:
            return DispatchResult(False, severity, "deduplicated", text)

        self.notifier.send(text)
        if not getattr(self.notifier, "delivers", True):
            # Nothing reached a human, so do not start the dedupe window: the
            # next check should keep printing rather than go quiet for 30 min.
            return DispatchResult(False, severity, "not_delivered", text)
        self._last_sent[fingerprint] = now
        return DispatchResult(True, severity, "sent", text)

    def send_text(self, text: str) -> None:
        """Escape hatch for one-off messages (crash loops, ticket approvals)."""
        self.notifier.send(text)

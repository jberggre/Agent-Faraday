"""Alert routing and Telegram delivery tests. No network calls are made."""
from __future__ import annotations

import io
import urllib.error

import pytest

from faraday_ops.health import Finding, Severity
from faraday_ops.notify import (
    MAX_RETRY_SLEEP_S,
    TELEGRAM_CHAT_ENV,
    TELEGRAM_TOKEN_ENV,
    AlertDispatcher,
    NotifyError,
    RecordingNotifier,
    TelegramNotifier,
    format_report,
    retry_after,
)


def finding(check: str, severity: Severity, detail: str = "detail") -> Finding:
    return Finding(check, severity, detail)


class FakeNotifier:
    """A channel that claims delivery, so the dedupe window can be tested."""

    delivers = True

    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


# -- formatting ------------------------------------------------------------
def test_report_omits_healthy_checks():
    text = format_report(
        [finding("disk /", Severity.CRITICAL, "96% used"), finding("http site", Severity.OK)],
        persona="nebula",
    )
    assert "CRITICAL" in text
    assert "disk /" in text
    assert "http site" not in text
    assert "1 other check(s) passing" in text


def test_report_warns():
    text = format_report([finding("tls x", Severity.WARN, "expires in 12 days")], persona="nebula")
    assert "WARNING" in text
    assert "12 days" in text


def test_report_all_healthy():
    assert "all checks healthy" in format_report([finding("a", Severity.OK)], persona="sparky")


# -- dispatch --------------------------------------------------------------
def test_below_min_severity_is_silent():
    notifier = RecordingNotifier()
    dispatcher = AlertDispatcher(notifier, min_severity=Severity.WARN)
    result = dispatcher.dispatch([finding("a", Severity.OK)])
    assert result.sent is False
    assert result.reason == "below_min_severity"
    assert notifier.messages == []


def test_warning_is_sent():
    notifier = FakeNotifier()
    dispatcher = AlertDispatcher(notifier)
    result = dispatcher.dispatch([finding("disk /", Severity.WARN)])
    assert result.sent is True
    assert len(notifier.messages) == 1


def test_duplicate_alerts_are_suppressed_then_resume():
    clock = {"now": 1000.0}
    notifier = FakeNotifier()
    dispatcher = AlertDispatcher(
        notifier, dedupe_window_s=60, clock=lambda: clock["now"]
    )
    faults = [finding("disk /", Severity.CRITICAL)]

    assert dispatcher.dispatch(faults).sent is True
    clock["now"] += 30
    second = dispatcher.dispatch(faults)
    assert second.sent is False
    assert second.reason == "deduplicated"

    clock["now"] += 31
    assert dispatcher.dispatch(faults).sent is True


def test_different_faults_are_not_deduplicated_against_each_other():
    clock = {"now": 0.0}
    notifier = FakeNotifier()
    dispatcher = AlertDispatcher(notifier, dedupe_window_s=600, clock=lambda: clock["now"])
    dispatcher.dispatch([finding("disk /", Severity.CRITICAL)])
    dispatcher.dispatch([finding("http site", Severity.CRITICAL)])
    assert len(notifier.messages) == 2


def test_recorder_is_not_reported_as_sent():
    """No credentials means printed, not sent, and the check must say so."""
    notifier = RecordingNotifier()
    result = AlertDispatcher(notifier).dispatch([finding("disk /", Severity.WARN)])
    assert result.sent is False
    assert result.reason == "not_delivered"
    assert notifier.messages  # still captured for the console


def test_undelivered_alerts_are_not_deduplicated():
    clock = {"now": 0.0}
    notifier = RecordingNotifier()
    dispatcher = AlertDispatcher(notifier, dedupe_window_s=600, clock=lambda: clock["now"])
    faults = [finding("disk /", Severity.CRITICAL)]

    assert dispatcher.dispatch(faults).reason == "not_delivered"
    assert dispatcher.dispatch(faults).reason == "not_delivered"
    assert len(notifier.messages) == 2


def test_notifier_without_the_attribute_is_assumed_to_deliver():
    class Plain:
        def __init__(self) -> None:
            self.messages: list[str] = []

        def send(self, text: str) -> None:
            self.messages.append(text)

    assert AlertDispatcher(Plain()).dispatch([finding("a", Severity.WARN)]).sent is True


# -- telegram --------------------------------------------------------------
def test_from_env_requires_both_values():
    with pytest.raises(NotifyError):
        TelegramNotifier.from_env({})
    with pytest.raises(NotifyError):
        TelegramNotifier.from_env({TELEGRAM_TOKEN_ENV: "t"})
    notifier = TelegramNotifier.from_env({TELEGRAM_TOKEN_ENV: "t", TELEGRAM_CHAT_ENV: "c"})
    assert notifier.chat_id == "c"


def test_send_posts_and_accepts_ok(monkeypatch):
    captured: dict[str, object] = {}

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["data"] = request.data
        return Response(b'{"ok": true, "result": {"message_id": 731}}')

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    notifier = TelegramNotifier("tok", "42")
    notifier.send("hello")

    assert "tok" in str(captured["url"])
    assert b"hello" in bytes(captured["data"])  # type: ignore[arg-type]
    assert notifier.last_message_id == 731
    assert notifier.last_response == {"ok": True, "result": {"message_id": 731}}


def test_send_raises_on_rejection(monkeypatch):
    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *a, **k: Response(b'{"ok": false, "description": "bad"}')
    )
    with pytest.raises(NotifyError, match="rejected"):
        TelegramNotifier("tok", "42").send("hi")


def test_send_raises_on_network_failure(monkeypatch):
    def boom(*args: object, **kwargs: object):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr("urllib.request.urlopen", boom)
    with pytest.raises(NotifyError, match="send failed"):
        TelegramNotifier("tok", "42").send("hi")


def _http_error(code: int, body: bytes) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.test", code, "boom", {}, io.BytesIO(body))


def test_retry_after_keeps_the_alert_budget():
    exc = _http_error(429, b'{"ok": false, "parameters": {"retry_after": 300}}')
    assert MAX_RETRY_SLEEP_S == 10.0
    assert retry_after(exc) == MAX_RETRY_SLEEP_S


def test_retry_after_takes_the_callers_cap():
    exc = _http_error(429, b'{"ok": false, "parameters": {"retry_after": 300}}')
    assert retry_after(exc, cap=60.0) == 60.0
    header_only = urllib.error.HTTPError(
        "https://example.test", 429, "boom", {"Retry-After": "300"}, io.BytesIO(b"")
    )
    assert retry_after(header_only, cap=60.0) == 60.0


def test_send_retries_a_429_then_succeeds(monkeypatch):
    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args: object) -> None:
            return None

    calls: list[int] = []

    def fake_urlopen(*args: object, **kwargs: object):
        calls.append(1)
        if len(calls) == 1:
            raise _http_error(429, b'{"ok": false, "parameters": {"retry_after": 0}}')
        return Response(b'{"ok": true, "result": {"message_id": 99}}')

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("faraday_ops.notify.time.sleep", lambda seconds: None)

    notifier = TelegramNotifier("tok", "42")
    notifier.send("hello")

    assert len(calls) == 2
    assert notifier.last_message_id == 99


def test_send_gives_up_after_three_server_errors(monkeypatch):
    calls: list[int] = []

    def fake_urlopen(*args: object, **kwargs: object):
        calls.append(1)
        raise _http_error(503, b'{"ok": false}')

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("faraday_ops.notify.time.sleep", lambda seconds: None)

    with pytest.raises(NotifyError, match="send failed"):
        TelegramNotifier("tok", "42").send("hello")

    assert len(calls) == 3

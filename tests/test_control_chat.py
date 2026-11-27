from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from faraday_ops.control import chat as chat_mod


class FakeHandler:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def __call__(self, state: Any, line: str, *, approve: Any = None) -> dict[str, Any]:
        self.calls.append((line, approve))
        state.transcript.append({"role": "user", "content": line})
        state.transcript.append({"role": "assistant", "content": "done"})
        return {"ok": True, "output": "done", "policy": None}


class StreamingHandler:
    def __call__(
        self,
        state: Any,
        line: str,
        *,
        approve: Any = None,
        on_delta: Any = None,
    ) -> dict[str, Any]:
        if on_delta is not None:
            on_delta("hel")
            on_delta("lo")
        state.transcript.append({"role": "assistant", "content": "hello"})
        return {"ok": True, "output": "hello", "policy": None}


def test_chat_stream_emits_deltas_and_a_final_payload() -> None:
    manager = chat_mod.ChatManager({}, handler=StreamingHandler())
    events: list[dict[str, Any]] = []

    prepared = manager.prepare({"message": "say hello"})
    payload = manager.stream(prepared, events.append)

    assert [event["type"] for event in events] == ["start", "delta", "delta"]
    assert [event.get("text") for event in events[1:]] == ["hel", "lo"]
    assert payload is not None
    assert payload["ok"] is True
    assert payload["output"] == "hello"
    assert payload["transcript"][-1] == {"role": "assistant", "content": "hello"}


def test_chat_stream_turns_an_ask_into_one_approval_event() -> None:
    manager = chat_mod.ChatManager({}, handler=StreamingHandler())
    events: list[dict[str, Any]] = []

    prepared = manager.prepare({"message": "/delegate worker inspect"})
    payload = manager.stream(prepared, events.append)

    assert payload is None
    assert len(events) == 1
    assert events[0]["type"] == "approval"
    assert events[0]["approval_required"] is True
    assert events[0]["approval"]["id"]


def test_chat_refuses_yolo_before_it_reaches_a_session() -> None:
    handler = FakeHandler()
    manager = chat_mod.ChatManager({}, handler=handler)

    with pytest.raises(chat_mod.ChatError) as caught:
        manager.handle({"message": "hello", "perms": "yolo"})

    assert caught.value.status == 400
    assert "yolo" in str(caught.value)
    assert handler.calls == []

    with pytest.raises(chat_mod.ChatError) as caught:
        manager.handle({"message": "/perms yolo"})
    assert caught.value.status == 400
    assert handler.calls == []


def test_chat_keeps_smart_or_manual_and_returns_transcript() -> None:
    handler = FakeHandler()
    manager = chat_mod.ChatManager({}, handler=handler)

    result = manager.handle({"message": "hello", "mode": "plan", "perms": "manual"})

    assert result["ok"] is True
    assert result["mode"] == "plan"
    assert result["perms"] == "manual"
    assert result["transcript"][-1] == {"role": "assistant", "content": "done"}
    assert handler.calls[0][0] == "hello"

    first_session = result["session_id"]
    result = manager.handle(
        {"message": "again", "session_id": first_session, "perms": "smart"}
    )
    assert result["session_id"] == first_session
    assert result["perms"] == "smart"


def test_chat_ask_becomes_approval_and_runs_only_after_approve() -> None:
    handler = FakeHandler()
    manager = chat_mod.ChatManager({}, handler=handler)

    pending = manager.handle({"message": "/delegate worker inspect the queue"})

    assert pending["approval_required"] is True
    assert pending["approval"]["id"]
    assert handler.calls == []

    result = manager.approve({"approval_id": pending["approval"]["id"], "approved": True})

    assert result["ok"] is True
    assert handler.calls[0][0] == "/delegate worker inspect the queue"
    assert callable(handler.calls[0][1])


def test_chat_denial_does_not_run_the_command() -> None:
    handler = FakeHandler()
    manager = chat_mod.ChatManager({}, handler=handler)
    pending = manager.handle({"message": "/delegate worker inspect"})

    result = manager.approve({"approval_id": pending["approval"]["id"], "approved": False})

    assert result["approved"] is False
    assert handler.calls == []


def test_chat_expired_approval_is_refused() -> None:
    now = [100.0]
    manager = chat_mod.ChatManager({}, handler=FakeHandler(), clock=lambda: now[0], approval_timeout_s=5)
    pending = manager.handle({"message": "/delegate worker inspect"})
    now[0] += 6

    with pytest.raises(chat_mod.ChatError) as caught:
        manager.approve({"approval_id": pending["approval"]["id"], "approved": True})

    assert caught.value.status == 410


def test_same_session_policy_is_serialized_until_the_turn_finishes() -> None:
    started = threading.Event()
    release = threading.Event()
    seen: list[tuple[str, str]] = []

    class BlockingHandler:
        def __call__(self, state: Any, line: str, *, approve: Any = None) -> dict[str, Any]:
            seen.append((line, state.session.perms))
            if line == "first":
                started.set()
                release.wait(2.0)
            return {"ok": True, "output": line, "policy": None}

    manager = chat_mod.ChatManager({}, handler=BlockingHandler())
    seed = manager.handle({"message": "seed", "perms": "manual"})
    session_id = seed["session_id"]
    results: list[dict[str, Any]] = []

    first = threading.Thread(
        target=lambda: results.append(
            manager.handle(
                {"message": "first", "session_id": session_id, "perms": "manual"}
            )
        )
    )
    second = threading.Thread(
        target=lambda: results.append(
            manager.handle(
                {"message": "second", "session_id": session_id, "perms": "smart"}
            )
        )
    )
    first.start()
    assert started.wait(1.0)
    second.start()
    time.sleep(0.05)
    # The second request is waiting for the per-session lock; it must not have
    # changed the policy of the turn that is still running.
    assert manager._states[session_id].session.perms == "manual"
    release.set()
    first.join(timeout=2.0)
    second.join(timeout=2.0)

    assert not first.is_alive() and not second.is_alive()
    assert seen == [
        ("seed", "manual"),
        ("first", "manual"),
        ("second", "smart"),
    ]
    assert manager._active == {}
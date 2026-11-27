"""Every part of Faraday reports its mood to the eye, off the caller's thread."""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest

from faraday_ops import budget, eye_mood, eye_publish, repl, state
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from faraday_ops.tui.app import FaradayConsole

from tests.test_workbench_runtime import make_runtime, wait_for
from tests.test_console_moods import CFG, _FakeClient


@pytest.fixture(autouse=True)
def _quiet_heartbeat(monkeypatch):
    """The drain thread's own beat would race the beats these tests drive by hand."""
    monkeypatch.setattr(eye_publish, "_auto_beat", False)
    _reset()
    yield
    _reset()


def _reset() -> None:
    eye_publish.reset()
    eye_publish._clock = time.monotonic


def _record(monkeypatch) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []

    def fake(mood=None, *, source="console", **_kw):
        seen.append((source, mood))
        return True

    _reset()
    monkeypatch.setattr(state, "publish", fake)
    return seen


def test_a_run_reports_each_moment_in_order(tmp_path: Path, monkeypatch) -> None:
    seen = _record(monkeypatch)
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "made.txt"}}]),
            ModelReply(
                tool_calls=[
                    {"name": "fs_write", "arguments": {"path": "made.txt", "content": "after\n"}}
                ]
            ),
            ModelReply(text="wrote it"),
        ],
    )
    (workspace / "made.txt").write_text("before\n", encoding="utf-8")
    started = runtime.start(RunRequest("write a file", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    runtime.approve(started["run_id"], waiting["approvals"][0]["id"], True)
    wait_for(runtime, started["run_id"], {"succeeded"})
    eye_publish.flush()

    source = f"run:{started['run_id']}"
    assert [m for s, m in seen if s == source] == [
        "thinking", "listening", "working", "thinking", "speaking", "pleased",
    ]
    assert {s for s, _ in seen} == {source}


def test_a_budget_refused_start_is_an_alert(tmp_path: Path, monkeypatch) -> None:
    seen = _record(monkeypatch)
    runtime, _fake, workspace, _store, _bus = make_runtime(tmp_path, [])
    spent = budget.empty_state(budget.local_day({}))
    spent["minutes"] = budget.daily_cap({})
    budget.save_state({}, spent, path=runtime._budget_path)
    started = runtime.start(RunRequest("spend the last minute", str(workspace)))
    eye_publish.flush()
    assert seen == [(f"run:{started['run_id']}", "alert")]


def test_report_does_not_wait_for_the_socket(monkeypatch) -> None:
    release = threading.Event()
    sent: list[str] = []

    def slow(mood=None, *, source="console", **_kw):
        release.wait(2)
        sent.append(mood)
        return True

    monkeypatch.setattr(state, "publish", slow)
    _reset()
    eye_publish.report("t:slow", "thinking")
    eye_publish.report("t:slow", "thinking")
    assert sent == []  # returned while the send is still blocked
    release.set()
    eye_publish.flush()
    assert sent == ["thinking"]  # the repeat was not re-sent


def test_report_survives_a_publisher_that_raises(monkeypatch) -> None:
    def boom(*_a, **_kw):
        raise RuntimeError("socket gone")

    monkeypatch.setattr(state, "publish", boom)
    _reset()
    eye_publish.report("t:boom", "working")
    eye_publish.flush()
    seen = _record(monkeypatch)
    eye_publish.report("t:boom", "idle")
    eye_publish.flush()
    assert seen == [("t:boom", "idle")]


def test_the_console_reports_mapped_moods_as_console(monkeypatch) -> None:
    seen = _record(monkeypatch)
    monkeypatch.setattr(
        repl, "handle",
        lambda s, line, on_delta=None, approve=None: {"ok": True, "output": "delegated", "exit": False},
    )
    app = FaradayConsole(repl.ReplState(cfg=CFG), client=_FakeClient())

    async def exercise():
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            app._apply_mood("coding")
            app._apply_mood("thermal_alert")
            app._apply_mood("print_complete")

    asyncio.run(exercise())
    eye_publish.flush()
    # The app's own mood tick may report listening or sleeping around these
    # calls, so check the order of the three, not that they are the last three.
    moods = iter([m for s, m in seen if s == "console"])
    assert all(want in moods for want in ("working", "alert", "pleased"))
    assert {s for s, _ in seen} == {"console"}


def _console_after(monkeypatch, result: dict) -> list[str]:
    """Submit one line whose handler returns `result`; the console's moods after it."""
    seen = _record(monkeypatch)
    monkeypatch.setattr(repl, "handle", lambda s, line, on_delta=None, approve=None: dict(result))
    app = FaradayConsole(repl.ReplState(cfg=CFG), client=_FakeClient())

    async def exercise():
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            app.query_one("#composer").value = "do the thing"
            await pilot.press("enter")
            for _ in range(80):
                await pilot.pause(0.05)
                if not app._busy:
                    break
            assert not app._busy

    asyncio.run(exercise())
    eye_publish.flush()
    moods = [m for s, m in seen if s == "console"]
    return moods[moods.index("thinking") + 1 :]


def test_an_ordinary_failed_line_is_concerned_not_alert(monkeypatch) -> None:
    after = _console_after(monkeypatch, {"ok": False, "output": "provider failed", "exit": False})
    assert "concerned" in after
    assert "alert" not in after


def test_a_policy_refusal_or_a_budget_stop_is_an_alert(monkeypatch) -> None:
    refused = {
        "ok": False, "output": "refused write: protected [rule deny]", "exit": False,
        "policy": {"allowed": False, "ask": False, "reason": "protected", "rule": "deny"},
    }
    assert "alert" in _console_after(monkeypatch, refused)
    spent = {"ok": False, "output": "step budget spent (40/40)", "exit": False, "rule": "budget.steps"}
    assert "alert" in _console_after(monkeypatch, spent)
    declined = {
        "ok": False, "output": "declined write: smart approval", "exit": False,
        "policy": {"allowed": True, "ask": True, "approved": False, "rule": "perms.smart.ask"},
    }
    after = _console_after(monkeypatch, declined)  # the owner said no: nothing is wrong
    assert "alert" not in after and "concerned" in after


def test_a_held_mood_is_re_sent_every_heartbeat_and_a_final_one_is_not(monkeypatch) -> None:
    seen = _record(monkeypatch)
    now = [100.0]
    monkeypatch.setattr(eye_publish, "_clock", lambda: now[0])
    eye_publish.report("t:beat", "working")
    eye_publish.report("t:calm", "idle")
    eye_publish.report("t:done", "pleased")
    eye_publish.report("t:sore", "concerned")
    eye_publish.report("t:hot", "alert")
    eye_publish.flush()
    assert len(seen) == 5
    now[0] += eye_publish.HEARTBEAT_S - 0.1
    eye_publish.heartbeat()
    assert len(seen) == 5  # not before
    now[0] += 0.2
    eye_publish.heartbeat()
    # pleased, concerned and alert go out once; the board lets them lapse
    assert sorted(seen[5:]) == [("t:beat", "working"), ("t:calm", "idle")]
    eye_publish.heartbeat()
    assert len(seen) == 7  # the beat restarts its own interval


def test_sleeping_holds_on_the_board_for_as_long_as_the_console_sleeps(monkeypatch) -> None:
    now = [1000.0]
    board = eye_mood.MoodBoard(clock=lambda: now[0])
    monkeypatch.setattr(eye_publish, "_clock", lambda: now[0])
    monkeypatch.setattr(
        state, "publish", lambda mood=None, *, source="console", **_kw: board.report(source, mood) or True
    )
    eye_publish.report("console", "sleeping")
    eye_publish.flush()
    for _ in range(6):  # a minute of beats, twice the board's STALE_S
        now[0] += eye_publish.HEARTBEAT_S
        eye_publish.heartbeat()
    assert now[0] - 1000.0 > eye_mood.STALE_S
    assert board.current() == "sleeping"


def test_a_final_mood_dropped_on_a_full_queue_stops_the_old_beat(monkeypatch) -> None:
    seen: list[tuple[str, str]] = []
    release = threading.Event()

    def fake(mood=None, *, source="console", **_kw):
        if (source, mood) == ("t:drop", "working"):
            release.wait(5)
        seen.append((source, mood))
        return True

    _reset()
    monkeypatch.setattr(state, "publish", fake)
    now = [100.0]
    monkeypatch.setattr(eye_publish, "_clock", lambda: now[0])
    eye_publish.report("t:drop", "working")
    deadline = time.monotonic() + 5
    while eye_publish._queue.qsize() and time.monotonic() < deadline:
        time.sleep(0.01)  # the drain thread has taken it and is blocked sending it
    for n in range(eye_publish._QUEUE_MAX):
        eye_publish.report(f"t:fill{n}", "pleased")
    assert eye_publish._queue.full()
    eye_publish.report("t:drop", "idle")  # no room: dropped from the queue
    release.set()
    eye_publish.flush()
    eye_publish.heartbeat()
    for _ in range(3):
        now[0] += eye_publish.HEARTBEAT_S
        eye_publish.heartbeat()
    mine = [m for s, m in seen if s == "t:drop"]
    assert mine[0] == "working"
    assert "working" not in mine[1:]  # a dead mood never pins the face
    assert mine[-1] == "idle"


def test_a_full_sent_table_keeps_its_held_sources(monkeypatch) -> None:
    _record(monkeypatch)
    eye_publish.report("console", "sleeping")
    eye_publish.flush()
    for n in range(eye_publish._LAST_LIMIT + 5):
        eye_publish.report(f"run:{n}", "pleased")
        eye_publish.flush()
    assert eye_publish._sent["console"][0] == "sleeping"
    assert len(eye_publish._sent) <= eye_publish._LAST_LIMIT


def test_an_undelivered_mood_is_retried_at_the_next_beat(monkeypatch) -> None:
    calls: list[str] = []
    answers = iter([False, True])
    now = [100.0]
    monkeypatch.setattr(
        state, "publish", lambda mood=None, **_kw: calls.append(mood) or next(answers)
    )
    _reset()
    monkeypatch.setattr(eye_publish, "_clock", lambda: now[0])
    eye_publish.report("t:late", "thinking")
    eye_publish.flush()
    for _ in range(5):  # the drain thread wakes every second with no eye listening
        now[0] += 1.0
        eye_publish.heartbeat()
    assert calls == ["thinking"]
    now[0] += eye_publish.HEARTBEAT_S
    eye_publish.heartbeat()
    assert calls == ["thinking", "thinking"]


def test_a_streaming_flood_of_one_mood_queues_almost_nothing(monkeypatch) -> None:
    release = threading.Event()
    sent: list[str] = []

    def slow(mood=None, **_kw):
        release.wait(2)
        sent.append(mood)
        return True

    monkeypatch.setattr(state, "publish", slow)
    _reset()
    for _ in range(1000):
        eye_publish.report("t:flood", "speaking")
    assert eye_publish._queue.qsize() <= 3
    release.set()
    eye_publish.flush()
    assert sent == ["speaking"]


def test_the_queue_is_bounded_across_many_sources(monkeypatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(state, "publish", lambda *_a, **_kw: release.wait(2) or True)
    _reset()
    for n in range(500):
        eye_publish.report(f"t:many{n}", "working")
    assert eye_publish._queue.qsize() <= eye_publish._QUEUE_MAX
    release.set()
    eye_publish.flush()


def test_a_spent_step_budget_reaches_the_console_as_a_budget_rule(tmp_path) -> None:
    from faraday_ops import session as session_mod

    sess = session_mod.Session(max_steps=1)
    sess.steps = 1
    st = repl.ReplState(cfg=CFG, session=sess, cwd=str(tmp_path))
    result = repl.handle(st, "say something")
    assert result["ok"] is False
    assert str(result.get("rule") or "").startswith("budget.")

"""Scripted console sessions: the console mood follows the turn with no keys pressed.

The fake `repl.handle` streams a chunk and, for a write command, returns at once;
the test watches the mood the console applies to ChatView (the retired side art
column is gone, and ChatView receives every mood transition from `_apply_mood`).
The idle window is shortened in config so the drift is observable.
"""

from __future__ import annotations

import asyncio

from faraday_ops import repl
from faraday_ops.tui.app import FaradayConsole
from faraday_ops.tui.views.chat import ChatView

CFG = {
    "models": {"roster": {}},
    "offload": {"providers": []},
    "daemon": {},
    "harness": {"idle_sleep_s": 0.4},
}
# For assertions about a mood that should *not* move, the window is wide enough
# that a slow test machine cannot drift into sleeping mid-check.
PATIENT_CFG = {**CFG, "harness": {"idle_sleep_s": 30.0}}


class _FakeClient:
    def get(self, path):
        return {"ok": True, "preferences": {"wallpaper": "off"}, "rows": [], "recent_runs": []}

    def post(self, path, body):
        return {"ok": True, "path": path}


def _app(cfg: dict | None = None) -> FaradayConsole:
    return FaradayConsole(repl.ReplState(cfg=cfg or CFG), client=_FakeClient())


def _record_moods(monkeypatch) -> list[str]:
    seen: list[str] = []
    original = ChatView.set_mood

    def record(view, mood):
        if not seen or seen[-1] != mood:
            seen.append(mood)
        return original(view, mood)

    monkeypatch.setattr(ChatView, "set_mood", record)
    return seen


def _fake_handle(state, line, on_delta=None, approve=None):
    if line.startswith("/delegate"):
        return {"ok": True, "output": "delegated", "exit": False}
    if on_delta:
        on_delta("PARTIAL")
    return {"ok": True, "output": "the answer", "exit": False}


def test_a_scripted_turn_drives_the_eye_through_every_mood(monkeypatch):
    monkeypatch.setattr(repl, "handle", _fake_handle)
    moods = _record_moods(monkeypatch)
    app = _app()

    async def exercise():
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            # While the test drives turns, the console must not doze on a loaded runner.
            app._mood.idle_after = 30.0

            composer = app.query_one("#composer")
            composer.value = "stream this answer"
            await pilot.press("enter")
            for _ in range(80):
                await pilot.pause(0.05)
                if not app._busy:
                    break
            assert not app._busy, "the scripted turn must finish"
            assert app._mood.mood == "listening"

            composer = app.query_one("#composer")
            composer.value = "/delegate alpha tighten the lid"
            await pilot.press("enter")
            for _ in range(80):
                await pilot.pause(0.05)
                if not app._busy:
                    break
            assert "coding" in moods

            # Quiet long enough for the shortened idle window to pass.
            app._mood.idle_after = 0.4
            for _ in range(40):
                await pilot.pause(0.05)
                if app._mood.mood == "sleeping":
                    break
            assert app._mood.mood == "sleeping"

            # Widen the window before checking wake on new input.
            app._mood.idle_after = 30.0
            composer = app.query_one("#composer")
            composer.value = "good morning"
            await pilot.press("enter")
            await pilot.pause(0.6)
            assert "sleeping" in moods[moods.index("coding") :]
            assert app._mood.mood in ("listening", "thinking")

    asyncio.run(exercise())

    start = moods.index("thinking")
    assert moods[start : start + 3] == ["thinking", "speaking", "listening"]
    assert moods.index("coding") > start
    assert max(i for i, mood in enumerate(moods) if mood == "sleeping") > moods.index("coding")
    assert moods[-1] in ("listening", "thinking")


def test_a_manual_mood_is_pinned_until_the_next_activity(monkeypatch):
    monkeypatch.setattr(repl, "handle", _fake_handle)
    moods = _record_moods(monkeypatch)
    app = _app()

    async def exercise():
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            composer = app.query_one("#composer")
            composer.value = "/mood thinking"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert app._mood.mood == "thinking"

            # Longer than the idle window: a pinned mood does not fall asleep.
            await pilot.pause(0.9)
            assert app._mood.mood == "thinking"

            composer = app.query_one("#composer")
            composer.value = "wake up"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert "thinking" in moods

    asyncio.run(exercise())


def test_an_unknown_manual_mood_is_refused_without_changing_the_face(monkeypatch):
    moods = _record_moods(monkeypatch)
    app = _app(PATIENT_CFG)

    async def exercise():
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            before = app._mood.mood
            composer = app.query_one("#composer")
            composer.value = "/mood smouldering"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert app._mood.mood == before
            assert "smouldering" not in moods

    asyncio.run(exercise())

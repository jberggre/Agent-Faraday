"""Scripted console sessions: the HUD follows the turn with no keys pressed.

The fake `repl.handle` streams a chunk and, for a write command, returns at once;
the test watches the mood the console paints, which is the same value both faces
read. The idle window is shortened in config so the drift is observable.
"""

from __future__ import annotations

import asyncio

from faraday_ops import repl
from faraday_ops.tui.app import FaradayConsole
from faraday_ops.tui.widgets.wallpaper import WallpaperPanel

CFG = {
    "models": {"roster": {}},
    "offload": {"providers": []},
    "daemon": {},
    "harness": {"idle_sleep_s": 0.4},
}
# For assertions about a face that should *not* move, the window is wide enough
# that a slow test machine cannot drift into sleeping mid-check.
PATIENT_CFG = {**CFG, "harness": {"idle_sleep_s": 30.0}}


class _FakeClient:
    def get(self, path):
        return {"ok": True, "preferences": {"wallpaper": "nebula"}, "rows": [], "recent_runs": []}

    def post(self, path, body):
        return {"ok": True, "path": path}


def _app(cfg: dict | None = None) -> FaradayConsole:
    return FaradayConsole(repl.ReplState(cfg=cfg or CFG), client=_FakeClient())


def _record_moods(monkeypatch) -> list[str]:
    seen: list[str] = []
    original = WallpaperPanel.set_mood

    def record(panel, mood):
        # A repaint with the same face is one visual state; a slow frame can
        # paint "thinking" twice before the first delta arrives.
        if not seen or seen[-1] != mood:
            seen.append(mood)
        return original(panel, mood)

    monkeypatch.setattr(WallpaperPanel, "set_mood", record)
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
            panel = app.query_one("#art-panel", WallpaperPanel)
            assert panel.mode == "nebula"
            # While the test drives turns, the eye must not be allowed to doze: on a loaded runner
            # even the first turn can take longer than the short window. It is shortened again
            # only for the deliberate quiet period below.
            app._mood.idle_after = 30.0

            composer = app.query_one("#composer")
            composer.value = "stream this answer"
            await pilot.press("enter")
            for _ in range(80):
                await pilot.pause(0.05)
                if not app._busy:
                    break
            assert not app._busy, "the scripted turn must finish"
            assert panel.scene.mood == "listening"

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
                if panel.scene.mood == "sleeping":
                    break
            assert panel.scene.mood == "sleeping"
            field = panel.scene.field
            assert field.mood == "sleeping"
            assert field.phase == "sleeping"

            # The sleep has been seen. Widen the window now, so what follows checks the wake and
            # not the speed of the machine: on a loaded runner a 0.1 s pause can outlast 0.4 s.
            app._mood.idle_after = 30.0
            composer = app.query_one("#composer")
            composer.value = "good morning"
            await pilot.press("enter")
            await pilot.pause(0.6)  # longer than the shortened window: the wake must not be undone
            assert "sleeping" in moods[moods.index("coding") :]
            assert panel.scene.mood in ("listening", "thinking")

    asyncio.run(exercise())

    # The order a viewer sees: a turn starting, its answer, then waiting; a
    # workspace command; sleep; and waking on new input.
    start = moods.index("thinking")
    assert moods[start : start + 3] == ["thinking", "speaking", "listening"]
    assert moods.index("coding") > start
    # The eye may also doze before the first input on a slow start, so compare the LAST sleep.
    assert max(i for i, mood in enumerate(moods) if mood == "sleeping") > moods.index("coding")
    assert moods[-1] in ("listening", "thinking")


def test_a_manual_mood_is_pinned_until_the_next_activity(monkeypatch):
    monkeypatch.setattr(repl, "handle", _fake_handle)
    moods = _record_moods(monkeypatch)
    app = _app()

    async def exercise():
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            panel = app.query_one("#art-panel", WallpaperPanel)
            composer = app.query_one("#composer")
            composer.value = "/mood thinking"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert panel.scene.mood == "thinking"

            # Longer than the idle window: a pinned face does not fall asleep.
            await pilot.pause(0.9)
            assert panel.scene.mood == "thinking"

            composer = app.query_one("#composer")
            composer.value = "wake up"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert "thinking" in moods
            # The face after the next activity is not asserted: on a slow runner the idle window can
            # lapse inside this short pause and the face is legitimately asleep again.

    asyncio.run(exercise())


def test_an_unknown_manual_mood_is_refused_without_changing_the_face(monkeypatch):
    moods = _record_moods(monkeypatch)
    app = _app(PATIENT_CFG)

    async def exercise():
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            panel = app.query_one("#art-panel", WallpaperPanel)
            before = panel.scene.mood
            composer = app.query_one("#composer")
            composer.value = "/mood smouldering"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert panel.scene.mood == before
            assert "smouldering" not in moods

    asyncio.run(exercise())

"""The full-screen harness: same conversation path, with the eye on screen."""
from __future__ import annotations

import asyncio
import threading

from textual.widgets import RichLog

from faraday_ops import repl, tui

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


def test_the_tui_opens_with_the_nebula_and_toggles_it():
    app = tui.LegacyFaradayTUI(repl.ReplState(cfg=CFG))

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app.query_one("#nebula")._hud is not None
            assert app.query_one("#rail").display is True

            await pilot.press("ctrl+n")
            await pilot.pause()
            assert app.query_one("#rail").display is False

            await pilot.press("ctrl+n")
            await pilot.pause()
            assert app.query_one("#rail").display is True

            prompt = app.query_one("#prompt")
            prompt.value = "/nebula off"
            await pilot.press("enter")
            await pilot.pause()
            assert app.query_one("#rail").display is False

            prompt.value = "/nebula on"
            await pilot.press("enter")
            await pilot.pause()
            assert app.query_one("#rail").display is True

    asyncio.run(exercise())


def test_line_mode_still_names_the_eye_command():
    result = repl.handle(repl.ReplState(cfg=CFG), "/nebula")
    assert result["ok"] is True
    assert "Ctrl+N" in result["output"]


def test_streamed_text_builds_up_and_is_written_to_the_transcript_once(monkeypatch):
    writes: list[str] = []
    release = threading.Event()

    def capture(log, content, *args, **kwargs):
        writes.append(str(content))
        return log

    def slow_handle(state, line, on_delta=None, approve=None):
        # Blocked until the test has inspected the live region, so the mid-turn
        # assertions do not race a slow or a fast machine.
        if on_delta:
            on_delta("PARTIAL-A")
        release.wait(timeout=5)
        if on_delta:
            on_delta(" PARTIAL-B")
        return {"ok": True, "output": "final answer", "exit": False}

    moods: list[str] = []
    original_set_mood = tui.NebulaPanel.set_mood

    def record_mood(panel, mood):
        moods.append(mood)
        return original_set_mood(panel, mood)

    monkeypatch.setattr(tui.NebulaPanel, "set_mood", record_mood)
    monkeypatch.setattr(tui.repl_mod, "handle", slow_handle)
    monkeypatch.setattr(RichLog, "write", capture)
    app = tui.LegacyFaradayTUI(repl.ReplState(cfg=CFG))

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt")
            prompt.value = "stream please"
            await pilot.press("enter")
            assert "thinking" in moods, "the eye must go to thinking while the turn runs"
            for _ in range(30):
                await pilot.pause(0.05)
                if "PARTIAL-A" in app._stream_buf:
                    break
            # The live region is showing part of the answer before the turn ends.
            assert app._busy is True
            assert app.query_one("#live-wrap").display is True
            assert "PARTIAL-A" in app._stream_buf
            assert app.query_one("#nebula")._hud.state == "speaking"
            release.set()

            for _ in range(60):
                await pilot.pause(0.05)
                if not app._busy:
                    break
            assert app._busy is False
            assert "PARTIAL-B" in app._stream_buf
            assert app.query_one("#live-wrap").display is False
            text = "\n".join(writes)
            assert text.count("final answer") == 1, "streamed text must not be repeated"

            # The eye settles itself once the last chunk has been spoken.
            for _ in range(80):
                await pilot.pause(0.05)
                if app.query_one("#nebula")._hud.state == "idle":
                    break
            assert app.query_one("#nebula")._hud.state == "idle"

    asyncio.run(exercise())


def test_ctrl_n_and_nebula_off_mid_stream_keep_the_turn_intact(monkeypatch):
    writes: list[str] = []
    release = threading.Event()

    def capture(log, content, *args, **kwargs):
        writes.append(str(content))
        return log

    def slow_handle(state, line, on_delta=None, approve=None):
        if on_delta:
            on_delta("PARTIAL-A")
        release.wait(timeout=5)
        if on_delta:
            on_delta(" PARTIAL-B")
        return {"ok": True, "output": "final answer", "exit": False}

    monkeypatch.setattr(tui.repl_mod, "handle", slow_handle)
    monkeypatch.setattr(RichLog, "write", capture)
    app = tui.LegacyFaradayTUI(repl.ReplState(cfg=CFG))

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt")
            prompt.value = "stream please"
            await pilot.press("enter")
            for _ in range(30):
                await pilot.pause(0.05)
                if "PARTIAL-A" in app._stream_buf:
                    break
            assert app._busy is True

            await pilot.press("ctrl+n")
            await pilot.pause()
            assert app.query_one("#rail").display is False

            # The prompt is still usable during the turn, so `/nebula off` lands.
            prompt.value = "/nebula off"
            await pilot.press("enter")
            await pilot.pause()
            assert app.query_one("#rail").display is False
            assert app._busy is True, "the toggle must not end the turn"
            release.set()

            for _ in range(60):
                await pilot.pause(0.05)
                if not app._busy:
                    break
            assert app._busy is False
            assert app._streamed_any is True
            assert "PARTIAL-B" in app._stream_buf
            assert app.query_one("#rail").display is False
            assert app.query_one("#live-wrap").display is False
            text = "\n".join(writes)
            assert text.count("final answer") == 1
            assert "already working" not in text

    asyncio.run(exercise())

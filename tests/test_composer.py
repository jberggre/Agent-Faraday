"""Composer completion (`/` commands, `@path` mentions) and history search."""
from __future__ import annotations

import asyncio

from textual.widgets import Input

from faraday_ops import history, repl
from faraday_ops.tui.app import FaradayConsole
from faraday_ops.tui.completion import COMMANDS, complete_value
from faraday_ops.tui.widgets.history_search import HistorySearch, reverse_matches

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


class _FakeClient:
    """Preferences and reads only; the completion tests never need a socket."""

    def get(self, path):
        if path.endswith("/preferences"):
            return {"ok": True, "preferences": {"wallpaper": "off"}}
        return {"ok": True, "rows": [], "recent_runs": []}

    def post(self, path, body):
        return {"ok": True, "path": path}


def test_slash_completion_comes_from_the_help_text():
    assert "/nebula" in COMMANDS
    assert complete_value("/ne") == "/nebula"
    assert complete_value("/nebula") is None
    # A slash with an argument is not a command name, and prose is untouched.
    assert complete_value("/mode plan") is None
    assert complete_value("hello world") is None


def test_at_mentions_complete_one_directory_level(tmp_path):
    (tmp_path / "faraday_ops" / "tui").mkdir(parents=True)
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    (tmp_path / ".env").write_text("x", encoding="utf-8")

    # A completed directory gains the separator so the next level can be typed.
    assert complete_value("explain @faraday_o", tmp_path) == "explain @faraday_ops/"
    assert complete_value("@faraday_ops/tu", tmp_path) == "@faraday_ops/tui/"
    assert complete_value("@README", tmp_path) == "@README.md"
    # Tab on an exact directory name steps into it.
    assert complete_value("@faraday_ops", tmp_path) == "@faraday_ops/"
    # Directories lead; hidden entries stay out of the way unless asked for.
    assert complete_value("@", tmp_path) == "@faraday_ops/"
    assert complete_value("@.en", tmp_path) == "@.env"
    # A closed mention or an unknown path suggests nothing.
    assert complete_value("@README.md ", tmp_path) is None
    assert complete_value("@nope", tmp_path) is None


def test_reverse_matches_are_newest_first_and_deduped():
    history = ["alpha", "beta nebula", "alpha", "nebula"]
    assert reverse_matches(history) == ["nebula", "alpha", "beta nebula"]
    assert reverse_matches(history, "NEB") == ["nebula", "beta nebula"]
    assert reverse_matches(history, "zzz") == []


def test_composer_ghost_completion_and_history_search():
    app = FaradayConsole(repl.ReplState(cfg=CFG), client=_FakeClient())
    app.state.history = ["first line", "check the nebula"]

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            composer = app.query_one("#composer", Input)
            composer.value = "/ne"
            for _ in range(25):
                await pilot.pause(0.02)
                if composer._suggestion:
                    break
            assert composer._suggestion == "/nebula"
            await pilot.press("tab")
            await pilot.pause()
            assert composer.value == "/nebula"

            composer.value = ""
            await pilot.press("ctrl+o")
            await pilot.pause()
            assert isinstance(app.screen, HistorySearch)
            app.screen.query_one("#history-input", Input).value = "neb"
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert not isinstance(app.screen, HistorySearch)
            assert composer.value == "check the nebula"
            assert composer.has_focus

    asyncio.run(exercise())


def test_a_submitted_line_is_written_to_the_shared_history(tmp_path, monkeypatch):
    """The composer's history is on disk, so the next session can search it."""
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    history.record("from an earlier session")
    state = repl.ReplState(cfg=CFG)
    repl.attach_history(state)
    app = FaradayConsole(state, client=_FakeClient())

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            composer = app.query_one("#composer", Input)
            composer.focus()
            composer.value = "/nebula"
            await pilot.press("enter")
            for _ in range(100):
                await pilot.pause(0.02)
                if history.load()[-1:] == ["/nebula"]:
                    break
            assert history.load() == ["from an earlier session", "/nebula"]

            # A command the REPL handles is recorded once, not twice: the app
            # must not write what `repl.handle` already wrote.
            composer.value = "/help"
            await pilot.press("enter")
            for _ in range(100):
                await pilot.pause(0.02)
                if history.load()[-1:] == ["/help"]:
                    break
            assert history.load().count("/help") == 1

    asyncio.run(exercise())


def test_up_and_down_walk_the_prompt_history():
    app = FaradayConsole(repl.ReplState(cfg=CFG), client=_FakeClient())
    app.state.history = ["first line", "check the nebula", "check the nebula"]

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            composer = app.query_one("#composer", Input)
            composer.focus()
            await pilot.press("up")
            assert composer.value == "check the nebula"
            await pilot.press("up")
            assert composer.value == "first line"
            await pilot.press("up")
            assert composer.value == "first line", "the oldest entry is a floor"
            await pilot.press("down")
            assert composer.value == "check the nebula"
            await pilot.press("down")
            assert composer.value == ""

    asyncio.run(exercise())


def test_the_half_typed_draft_comes_back_and_editing_stops_the_walk():
    app = FaradayConsole(repl.ReplState(cfg=CFG), client=_FakeClient())
    app.state.history = ["first line", "second line"]

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            composer = app.query_one("#composer", Input)
            composer.focus()
            composer.value = "half typed"
            await pilot.press("up")
            assert composer.value == "second line"
            await pilot.press("down")
            assert composer.value == "half typed"

            # Editing a recalled line breaks the walk; the edit becomes the draft.
            await pilot.press("up")
            composer.value = "edited line"
            await pilot.press("up")
            assert composer.value == "second line"
            await pilot.press("down")
            assert composer.value == "edited line"

    asyncio.run(exercise())


def test_a_submitted_line_is_immediately_recallable_with_up():
    app = FaradayConsole(repl.ReplState(cfg=CFG), client=_FakeClient())

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            composer = app.query_one("#composer", Input)
            composer.focus()
            composer.value = "/nebula"
            await pilot.press("enter")
            await pilot.pause()
            await pilot.press("up")
            assert composer.value == "/nebula"

    asyncio.run(exercise())

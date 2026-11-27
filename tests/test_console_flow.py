"""Task 9 flow: stream once, tool cards, approvals, cancel and editor writes."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

from textual.widgets import RichLog

from faraday_ops import repl
from faraday_ops.tui import app as console_app

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


class _FakeClient:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def get(self, path):
        self.calls.append(("GET", path))
        if path.endswith("/preferences"):
            return {
                "ok": True,
                "preferences": {
                    "wallpaper": "off",
                    "sidebar": ["home", "runs", "agents"],
                },
            }
        if path.endswith("/bootstrap"):
            return {
                "ok": True,
                "recent_runs": [
                    {
                        "id": "run-1",
                        "agent": "builder",
                        "status": "done",
                        "prompt": "fix it",
                    }
                ],
            }
        if path.endswith("/workspaces"):
            return {
                "ok": True,
                "roots": ["/tmp"],
                "rows": [{"id": "ws-1", "label": "tmp", "status": "clean"}],
            }
        if path.endswith("/agents"):
            return {"ok": True, "agents": [{"name": "builder", "role": "coder"}]}
        if path.endswith("/automations"):
            return {"ok": True, "rows": [{"name": "nightly", "cadence": "daily"}]}
        return {"ok": True, "rows": []}

    def post(self, path, body):
        self.calls.append(("POST", path))
        return {"ok": True, "path": path, "body": body}


class _RunClient(_FakeClient):
    """The workbench run contract used by the console chat path."""

    def post(self, path, body):
        self.calls.append(("POST", path))
        if path == "/v1/workbench/runs":
            return {"ok": True, "run": {"id": "run-42", "status": "running"}}
        return {"ok": True}

    def stream(self, path):
        self.calls.append(("STREAM", path))
        yield {"kind": "run.delta", "run_id": "run-42", "data": {"text": "hello "}}
        yield {
            "kind": "run.tool",
            "run_id": "run-42",
            "data": {
                "tool": "fs_read",
                "target": "notes.txt",
                "result": {"ok": True, "output": "notes"},
            },
        }
        yield {
            "kind": "run.done",
            "run_id": "run-42",
            "data": {
                "status": "succeeded",
                "reason": "completed",
                "text": "hello world",
            },
        }


def _app(**kwargs):
    return console_app.FaradayConsole(
        repl.ReplState(cfg=CFG), client=_FakeClient(), **kwargs
    )


async def _wait_for(pilot, predicate, tries: int = 400):
    for _ in range(tries):
        await pilot.pause(0.02)
        if predicate():
            return
    raise AssertionError("condition did not become true")


def test_a_streamed_turn_stays_in_the_transcript_once_and_renders_a_tool_card(monkeypatch):
    writes: list[str] = []
    release = threading.Event()

    def capture(log, content, *args, **kwargs):
        writes.append(str(content))
        return log

    def slow_handle(state, line, on_delta=None, approve=None):
        if on_delta:
            on_delta("STREAM-A")
        release.wait(timeout=5)
        if on_delta:
            on_delta(" STREAM-B")
        return {
            "ok": True,
            "output": "STREAM-A STREAM-B",
            "exit": False,
            "policy": {"rule": "workspace", "action": "fs_write", "allowed": True},
        }

    monkeypatch.setattr(console_app.repl_mod, "handle", slow_handle)
    monkeypatch.setattr(RichLog, "write", capture)
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            composer = app.query_one("#composer")
            composer.value = "stream please"
            await pilot.press("enter")
            await _wait_for(pilot, lambda: "STREAM-A" in app._stream_buf)
            assert app._busy is True
            assert app.query_one("#live-wrap").display is True
            release.set()
            await _wait_for(pilot, lambda: not app._busy)
            assert app.query_one("#live-wrap").display is False
            text = "\n".join(writes)
            assert text.count("STREAM-A STREAM-B") == 1, (
                "the streamed answer is committed to the transcript exactly once"
            )
            cards = app.query_one("#view-chat").tool_cards()
            assert len(cards) == 1
            assert cards[0].state == "ok"
            assert cards[0].title == "workspace"

    asyncio.run(exercise())


def test_approval_is_a_modal_and_a_denial_does_not_approve(monkeypatch):
    seen: list[bool] = []
    release = threading.Event()

    def gated(state, line, on_delta=None, approve=None):
        decision = SimpleNamespace(reason="write a file", rule="workspace")
        if approve is not None:
            seen.append(approve(decision, "fs_write"))
        release.wait(timeout=5)
        return {"ok": True, "output": "done", "exit": False}

    monkeypatch.setattr(console_app.repl_mod, "handle", gated)
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app.query_one("#composer").value = "write it"
            await pilot.press("enter")
            await _wait_for(
                pilot, lambda: app.screen.__class__.__name__ == "ApprovalScreen"
            )
            await pilot.press("n")
            await _wait_for(pilot, lambda: not app._busy)
            assert seen == [False]
            release.set()

    asyncio.run(exercise())


def test_approval_yes_is_single_use_and_reaches_the_worker(monkeypatch):
    seen: list[bool] = []

    def gated(state, line, on_delta=None, approve=None):
        decision = SimpleNamespace(reason="run a tool", rule="shell")
        seen.append(bool(approve and approve(decision, "shell_run")))
        return {"ok": True, "output": "ran", "exit": False}

    monkeypatch.setattr(console_app.repl_mod, "handle", gated)
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app.query_one("#composer").value = "run it"
            await pilot.press("enter")
            await _wait_for(
                pilot, lambda: app.screen.__class__.__name__ == "ApprovalScreen"
            )
            await pilot.press("y")
            await _wait_for(pilot, lambda: not app._busy)
            assert seen == [True]
            assert app._approval is None

    asyncio.run(exercise())


def test_cancel_marks_the_turn_and_does_not_leak_busy(monkeypatch):
    release = threading.Event()
    writes: list[str] = []

    def capture(log, content, *args, **kwargs):
        writes.append(str(content))
        return log

    def slow(state, line, on_delta=None, approve=None):
        release.wait(timeout=5)
        return {"ok": True, "output": "late answer", "exit": False}

    monkeypatch.setattr(console_app.repl_mod, "handle", slow)
    monkeypatch.setattr(RichLog, "write", capture)
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app.query_one("#composer").value = "long one"
            await pilot.press("enter")
            await _wait_for(pilot, lambda: app._busy)
            app.action_cancel_turn()
            assert app._cancel_requested.is_set()
            # The event the turn hands to offload.run, not a console-only flag.
            assert app.state.cancel.is_set()
            release.set()
            await _wait_for(pilot, lambda: not app._busy)
            assert app._busy is False
            assert app._last_result is not None
            assert "late answer" not in "\n".join(writes)

    asyncio.run(exercise())


def test_keyboard_navigation_and_command_palette_reach_views():
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+b")
            await pilot.pause()
            await pilot.press("down")
            await pilot.press("enter")
            await pilot.pause()
            assert app.active_view == "runs"
            assert app.query_one("#view-runs").display is True

            await pilot.press("ctrl+k")
            await pilot.pause()
            palette_input = app.screen.query_one("#palette-input")
            palette_input.value = "agents"
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert app.active_view == "agents"

    asyncio.run(exercise())


def test_resume_renders_saved_messages_once(monkeypatch):
    writes: list[str] = []

    def capture(log, content, *args, **kwargs):
        writes.append(str(content))
        return log

    monkeypatch.setattr(RichLog, "write", capture)
    state = repl.ReplState(
        cfg=CFG,
        transcript=[
            {"role": "user", "content": "old question"},
            {"role": "assistant", "content": "old answer"},
        ],
        resumed=True,
    )
    app = console_app.FaradayConsole(state, client=_FakeClient())

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert any("old question" in item for item in writes)
            assert any("old answer" in item for item in writes)

    asyncio.run(exercise())


def test_editor_saves_only_after_approval_and_a_refusal_is_byte_identical(
    tmp_path, monkeypatch
):
    target = tmp_path / "notes.txt"
    target.write_text("before\n", encoding="utf-8")
    before = target.read_bytes()
    app = _app(cwd=tmp_path)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+e")
            await pilot.pause()
            editor = app.screen
            assert editor.load_file("notes.txt")
            editor.query_one("#editor-text").text = "after\n"
            await pilot.press("ctrl+s")
            await pilot.pause()
            await pilot.press("n")
            await pilot.pause()
            assert target.read_bytes() == before

            await pilot.press("ctrl+s")
            await pilot.pause()
            await pilot.press("y")
            await pilot.pause()
            assert target.read_text(encoding="utf-8") == "after\n"

    asyncio.run(exercise())


def test_editor_refuses_traversal_and_symlink_escapes(tmp_path):
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    link = tmp_path / "link.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        return
    app = _app(cwd=tmp_path)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+e")
            await pilot.pause()
            editor = app.screen
            assert editor.load_file("../outside.txt") is False
            assert editor.load_file("link.txt") is False
            assert editor.query_one("#editor-status").render()

    asyncio.run(exercise())


def test_all_read_only_pages_refresh_from_the_fake_contract():
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            for name in (
                "runs",
                "work",
                "automations",
                "agents",
                "mcp",
                "plugins",
                "settings",
                "logs",
            ):
                app._set_view(name)
                await pilot.pause()
                assert app.active_view == name
                assert app.query_one(f"#view-{name}").display is True

    asyncio.run(exercise())


def test_workbench_chat_streams_the_same_run_events_as_the_web():
    client = _RunClient()
    app = console_app.FaradayConsole(
        repl.ReplState(cfg=CFG), client=client, workbench_chat=True
    )

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app.query_one("#composer").value = "read notes"
            await pilot.press("enter")
            await _wait_for(pilot, lambda: not app._busy)
            assert any(
                method == "POST" and path == "/v1/workbench/runs"
                for method, path in client.calls
            )
            assert ("STREAM", "/v1/workbench/events?run_id=run-42") in client.calls
            assert app._last_result is not None
            assert app._last_result.get("run_id") == "run-42"
            assert app._active_run_id == ""
            cards = app.query_one("#view-chat").tool_cards()
            assert any(card.title == "fs_read" and card.state == "ok" for card in cards)

    asyncio.run(exercise())


def test_a_console_opened_outside_the_roots_runs_in_the_first_root(tmp_path):
    """`faraday` started from ~/Desktop must still answer, not refuse every line.

    The control service only accepts workspaces inside the configured roots, so
    the console sends the first root instead of the shell's folder, and says so.
    """
    root = tmp_path / "repo"
    root.mkdir()
    elsewhere = tmp_path / "Desktop"
    elsewhere.mkdir()
    cfg = {**CFG, "workbench": {"workspaces": {"roots": [str(root)]}}}
    bodies = []

    class Recording(_RunClient):
        def post(self, path, body):
            if path == "/v1/workbench/runs":
                bodies.append(body)
            return super().post(path, body)

    client = Recording()
    app = console_app.FaradayConsole(
        repl.ReplState(cfg=cfg, cwd=str(elsewhere)),
        cwd=str(elsewhere),
        client=client,
        workbench_chat=True,
    )

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app.query_one("#composer").value = "hello"
            await pilot.press("enter")
            await _wait_for(pilot, lambda: not app._busy)

    asyncio.run(exercise())
    assert bodies and bodies[0]["workspace"] == str(root.resolve())
    assert app.workspace_notice and str(root.resolve()) in app.workspace_notice


def test_a_console_opened_inside_a_root_keeps_its_folder(tmp_path):
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    cfg = {**CFG, "workbench": {"workspaces": {"roots": [str(root)]}}}
    app = console_app.FaradayConsole(
        repl.ReplState(cfg=cfg, cwd=str(root / "pkg")),
        cwd=str(root / "pkg"),
        client=_RunClient(),
        workbench_chat=True,
    )
    assert app.run_workspace == str((root / "pkg").resolve())
    assert not app.workspace_notice

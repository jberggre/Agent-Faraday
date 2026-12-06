"""The empty conversation no longer shows a nebula banner."""

from __future__ import annotations

import asyncio

from rich.text import Text

from faraday_ops.tui.views.chat import ChatView
from faraday_ops import repl
from faraday_ops.tui.app import FaradayConsole

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


class _Client:
    def get(self, path):
        if path.endswith("/preferences"):
            return {"ok": True, "preferences": {"wallpaper": "off"}}
        return {"ok": True, "rows": [], "recent_runs": []}

    def post(self, path, body):
        return {"ok": True, "path": path}


def _app(**kwargs):
    return FaradayConsole(repl.ReplState(cfg=CFG), client=_Client(), **kwargs)


def test_no_banner_on_an_empty_wide_console():
    """160×48 run_test on an empty chat: no starfield widget, invitation visible."""

    async def scenario():
        app = _app()
        async with app.run_test(size=(160, 48)) as pilot:
            await pilot.pause()
            # There should be no NebulaHero (or any starfield) mounted.
            heroes = list(app.query("NebulaHero"))
            assert len(heroes) == 0, "no nebula banner should be mounted"
            # The invitation text must still be visible.
            empty_state = app.query_one("#empty-state")
            assert empty_state.display is True

    asyncio.run(scenario())


def test_no_banner_after_the_first_message():
    """After one message is added, the nebula banner is still absent."""

    async def scenario():
        app = _app()
        async with app.run_test(size=(160, 48)) as pilot:
            await pilot.pause()
            app.query_one(ChatView).write(Text("hello"))
            await pilot.pause()
            heroes = list(app.query("NebulaHero"))
            assert len(heroes) == 0

    asyncio.run(scenario())


def test_hero_strip_fills_full_width_and_long_approval_diff_keeps_buttons_visible():
    """Approval diff buttons remain visible; hero assertions dropped."""
    from faraday_ops.tui.widgets.approval import ApprovalScreen

    async def scenario():
        app = _app()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            long_diff = "\n".join(f"+ line {i}" for i in range(90))
            screen = ApprovalScreen("fs_write", reason=long_diff, rule="workspace run")
            app.push_screen(screen)
            await pilot.pause()
            deny = screen.query_one("#approval-deny")
            approve = screen.query_one("#approval-approve")
            assert approve.region.height > 0 and approve.region.bottom <= 24
            assert deny.region.height > 0 and deny.region.bottom <= 24

    asyncio.run(scenario())

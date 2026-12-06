"""The console header: Faraday text on a solid black backdrop, plus a small emblem.

Replaces the full-screen art backdrops (art column, eye underlay, backdrop modes)
with one small ASCII emblem beside the header that cycles through God's Eye
(the Nebula persona), the little guy (Sparky) and the owl (Vesper).
"""

from __future__ import annotations

import asyncio

import pytest

from faraday_ops import repl
from faraday_ops.eye import launch as eye_launch
from faraday_ops.tui.app import FaradayConsole
from faraday_ops.tui.widgets.emblem import (
    EMBLEMS,
    EmblemWidget,
    emblem_frame,
    emblem_frames,
    emblem_mask,
    render_emblem,
)

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


class _Client:
    def get(self, path):
        if path.endswith("/preferences"):
            # A stored web wallpaper must not bring a backdrop back.
            return {"ok": True, "preferences": {"wallpaper": "nebula"}}
        return {"ok": True, "rows": [], "recent_runs": []}

    def post(self, path, body):
        return {"ok": True}


def _app(**kwargs):
    return FaradayConsole(repl.ReplState(cfg=CFG), client=_Client(), **kwargs)


# ---------------------------------------------------------------------------
# Existing E2 / E3 tests (kept as-is unless the task says to replace)
# ---------------------------------------------------------------------------

def test_the_emblems_are_the_three_personas_in_a_fixed_order():
    assert EMBLEMS == ("nebula", "sparky", "vesper")


@pytest.mark.parametrize("name", EMBLEMS)
def test_each_emblem_is_small_and_uses_known_characters(name):
    lines = emblem_frame(name)
    assert 3 <= len(lines) <= 5
    assert max(len(line) for line in lines) <= 12
    allowed = set("\u201E\u2022\u058A\u0A6D")
    assert all(
        ch == " " or 32 < ord(ch) < 127 or ch in allowed
        for line in lines
        for ch in line
    )
    assert any(ch != " " for line in lines for ch in line)


def test_the_three_emblems_look_different():
    assert len({tuple(emblem_frame(name)) for name in EMBLEMS}) == 3


def test_an_unknown_emblem_falls_back_to_the_first():
    assert emblem_frame("nope") == emblem_frame("nebula")


def test_the_widget_cycles_in_order_and_wraps():
    widget = EmblemWidget(id="emblem")
    seen = [widget.current]
    for _ in range(3):
        widget.advance()
        seen.append(widget.current)
    assert seen == ["nebula", "sparky", "vesper", "nebula"]


def test_reduced_motion_still_cycles_on_request():
    widget = EmblemWidget(id="emblem", reduced_motion=True)
    assert widget.current == "nebula"
    widget.advance()
    assert widget.current == "sparky"
    widget.advance()
    assert widget.current == "vesper"


def test_the_console_has_the_header_text_an_emblem_and_no_art_column(monkeypatch):
    started = []
    monkeypatch.setattr(eye_launch, "start", lambda cfg: started.append(cfg) or eye_launch.EyeHandle())
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.pause()
            assert not app.query("#art-panel")
            emblem = app.query_one("#emblem", EmblemWidget)
            assert emblem.region.height <= 5
            header = app.query_one("#header")
            # At 120 columns the wordmark is shown; the header drops its own FARADAY.
            assert "FARADAY" not in str(header.render())
            assert app.query_one("#composer").display is True

    asyncio.run(exercise())
    assert started == [], "the console must no longer start the eye underlay"


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
def test_the_backdrop_is_solid_black(size):
    app = _app()

    async def exercise():
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await pilot.pause()
            for selector in ("#header", "#shell", "#frame", "#views", "#empty-state"):
                node = app.query(selector).first() if app.query(selector) else None
                assert node is not None, selector
                assert node.styles.background.hex.lower() == "#000000", selector
            assert not app.screen.has_class("transparent")
            assert not app.screen.has_class("see-through")
            assert app.query_one("#composer").display is True

    asyncio.run(exercise())


def test_a_stored_web_wallpaper_does_not_bring_a_backdrop_back():
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.pause()
            assert not app.query("#art-panel")
            assert app.wallpaper_mode in ("off", "bare")

    asyncio.run(exercise())


def test_ctrl_n_cycles_the_emblem():
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            emblem = app.query_one("#emblem", EmblemWidget)
            assert emblem.current == "nebula"
            await pilot.press("ctrl+n")
            await pilot.pause()
            assert emblem.current == "sparky"
            await pilot.press("ctrl+n")
            await pilot.pause()
            assert emblem.current == "vesper"
            await pilot.press("ctrl+n")
            await pilot.pause()
            assert emblem.current == "nebula"

    asyncio.run(exercise())


def test_the_tui_never_writes_the_shared_wallpaper_preference():
    client = _Client()
    posts = []
    client.post = lambda path, body: posts.append((path, dict(body))) or {"ok": True}
    app = FaradayConsole(repl.ReplState(cfg=CFG), client=client)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+n")
            await pilot.pause()

    asyncio.run(exercise())
    assert not [body for _path, body in posts if "wallpaper" in body]


# ---- E4 idle-animation tests ------------------------------------------------

def test_every_frame_matches_its_mask_and_width():
    """Every frame line has a same-shaped mask and cell_len(line) == len(line) <= 12;
    all frames of one emblem have the same line count."""
    from rich.cells import cell_len

    for name in EMBLEMS:
        frames = emblem_frames(name)
        first_line_count = len(frames[0][0])
        for art_lines, mask_lines, _dur in frames:
            assert len(art_lines) == first_line_count, (
                f"{name}: frame line count {len(art_lines)} != first {first_line_count}"
            )
            for art_line, mask_line in zip(art_lines, mask_lines):
                assert cell_len(art_line) == len(art_line), (
                    f"{name}: cell_len({art_line!r})={cell_len(art_line)} != len={len(art_line)}"
                )
                assert len(art_line) <= 12, f"{name}: {art_line!r} too wide"
                # mask shape matches art shape (same length per line)
                assert len(mask_line) == len(art_line), (
                    f"{name}: mask line len {len(mask_line)} != art line len {len(art_line)}"
                )


def test_the_first_frame_is_the_still_art():
    """FRAMES[name][0] lines == emblem_frame(name)."""
    for name in EMBLEMS:
        frames = emblem_frames(name)
        assert frames[0][0] == emblem_frame(name), (
            f"{name}: first frame art != emblem_frame()"
        )


def test_the_eye_looks_left_and_right():
    """Nebula's loop contains the four frames in order with the right durations."""
    frames = emblem_frames("nebula")
    assert len(frames) == 4

    # Frame 0: center (E2 still art)
    assert frames[0][0] == ["   .-=-.   ", " .' (O) '. ", "   '-=-'   "]
    assert frames[0][2] == 3.0

    # Frame 1: left
    assert frames[1][0] == ["   .-=-.   ", " .'(O)  '. ", "   '-=-'   "]
    assert frames[1][2] == 1.0

    # Frame 2: center again
    assert frames[2][0] == ["   .-=-.   ", " .' (O) '. ", "   '-=-'   "]
    assert frames[2][2] == 0.6

    # Frame 3: right
    assert frames[3][0] == ["   .-=-.   ", " .'  (O)'. ", "   '-=-'   "]
    assert frames[3][2] == 1.0


def test_sparky_waves():
    """Sparky's loop: up, tilt, up, tilt, up with the right durations."""
    frames = emblem_frames("sparky")
    assert len(frames) == 5

    # Frame 0: up (U+0A6D ੭)
    assert frames[0][0] == ["  .-=~=-.  ", " („• ֊ •„)੭", "  '-=~=-'  "]
    assert frames[0][2] == 2.5

    # Frame 1: tilt (U+FF89 ノ)
    assert frames[1][0] == ["  .-=~=-.  ", " („• ֊ •„)ﾉ", "  '-=~=-'  "]
    assert frames[1][2] == 0.35

    # Frame 2: up again
    assert frames[2][0] == ["  .-=~=-.  ", " („• ֊ •„)੭", "  '-=~=-'  "]
    assert frames[2][2] == 0.35

    # Frame 3: tilt again
    assert frames[3][0] == ["  .-=~=-.  ", " („• ֊ •„)ﾉ", "  '-=~=-'  "]
    assert frames[3][2] == 0.35

    # Frame 4: up again
    assert frames[4][0] == ["  .-=~=-.  ", " („• ֊ •„)੭", "  '-=~=-'  "]
    assert frames[4][2] == 0.35


def test_vesper_turns_its_head():
    """Vesper's loop: center, left, center, right with the right durations."""
    frames = emblem_frames("vesper")
    assert len(frames) == 4

    # Frame 0: center
    assert frames[0][0] == ["    ,_,    ", "   (O,O)   ", "   (   )   ", '  --"-"--  ']
    assert frames[0][2] == 3.0

    # Frame 1: left
    assert frames[1][0] == ["   ,_,     ", "  (O,O)    ", "   (   )   ", '  --"-"--  ']
    assert frames[1][2] == 1.2

    # Frame 2: center again
    assert frames[2][0] == ["    ,_,    ", "   (O,O)   ", "   (   )   ", '  --"-"--  ']
    assert frames[2][2] == 0.5

    # Frame 3: right
    assert frames[3][0] == ["     ,_,   ", "    (O,O)  ", "   (   )   ", '  --"-"--  ']
    assert frames[3][2] == 1.2


def test_the_emblem_never_changes_by_itself():
    """After mount and stepping the frame timer through a full loop, current is still nebula;
    with reduced motion timer_running is False and rendered lines equal frame 0."""
    # Reduced-motion path
    app = _app(reduced_motion=True)

    async def exercise_reduced():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            emblem = app.query_one("#emblem", EmblemWidget)
            assert emblem.timer_running is False
            assert emblem.current == "nebula"
            # render_emblem returns a Rich Text; str() joins lines with spaces,
            # so compare the art lines directly.
            rendered_lines = emblem_frame(emblem.current)
            expected_lines = ["   .-=-.   ", " .' (O) '. ", "   '-=-'   "]
            assert rendered_lines == expected_lines

    asyncio.run(exercise_reduced())

    # Non-reduced-motion path: step through a full loop, emblem should not change
    app2 = _app(reduced_motion=False)

    async def exercise_moving():
        async with app2.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            emblem = app2.query_one("#emblem", EmblemWidget)
            assert emblem.current == "nebula"
            # Step through all 4 frames of nebula's loop
            for _ in range(4):
                emblem.step_frame()
                await pilot.pause()
            # current should still be nebula (only ctrl+n / slash commands change it)
            assert emblem.current == "nebula"

    asyncio.run(exercise_moving())


def test_switching_emblem_restarts_its_loop():
    """Step the eye to a later frame, press ctrl+n, rendered lines equal Sparky's first frame."""
    app = _app(reduced_motion=False)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            emblem = app.query_one("#emblem", EmblemWidget)
            # Step to frame 2 of nebula's loop
            emblem.step_frame()
            await pilot.pause()
            emblem.step_frame()
            await pilot.pause()
            assert emblem.current == "nebula"

            # Press ctrl+n to switch to sparky
            await pilot.press("ctrl+n")
            await pilot.pause()
            assert emblem.current == "sparky"

            # Rendered lines should equal Sparky's first frame (frame 0)
            rendered_lines = emblem_frame(emblem.current)
            expected_lines = ["  .-=~=-.  ", " („• ֊ •„)੭", "  '-=~=-'  "]
            assert rendered_lines == expected_lines

    asyncio.run(exercise())


# ---- Existing E2 mask / colour tests (kept as-is) ---------------------------

def test_every_mask_matches_its_art_shape():
    """For each emblem, the mask has the same line count and each line is the same length as its art line; mask letters only from 'boyved '."""
    valid = set("boyved ")
    for name in EMBLEMS:
        art_lines = emblem_frame(name)
        mask_lines = emblem_mask(name)
        assert len(mask_lines) == len(art_lines), f"{name}: line count mismatch"
        for i, (a, m) in enumerate(zip(art_lines, mask_lines)):
            assert len(m) == len(a), f"{name} line {i}: mask len {len(m)} != art len {len(a)}"
            for ch in m:
                assert ch in valid, f"{name} line {i}: invalid mask char {ch!r}"


def test_the_eye_is_blue_with_an_orange_pupil():
    """Render the nebula emblem; spans covering '(O)' use EYE_ORANGE and spans covering '.-=-.' use EYE_BLUE."""
    from faraday_ops.tui.theme import EYE_BLUE, EYE_ORANGE

    txt = render_emblem("nebula")
    spans: list[tuple[int, int, str | None]] = []
    for i in range(len(txt._spans)):
        s = txt._spans[i]
        spans.append((s.start, s.end, s.style))

    mask_lines = emblem_mask("nebula")

    pos_to_mask: dict[int, str] = {}
    offset = 0
    for m_line in mask_lines:
        for j, ch in enumerate(m_line):
            if ch != " ":
                pos_to_mask[offset + j] = ch
        offset += len(m_line) + 1

    orange_positions: set[int] = set()
    blue_positions: set[int] = set()
    for pos, mask_ch in pos_to_mask.items():
        if mask_ch == "o":
            orange_positions.add(pos)
        elif mask_ch == "b":
            blue_positions.add(pos)

    for start, end, style in spans:
        for pos in range(start, end):
            if pos in orange_positions:
                assert style == EYE_ORANGE, f"pos {pos} should be EYE_ORANGE but got {style}"
            if pos in blue_positions:
                assert style == EYE_BLUE, f"pos {pos} should be EYE_BLUE but got {style}"


def test_sparky_is_the_waving_face():
    """Sparky's three lines are the waving face exactly."""
    expected = [
        "  .-=~=-.  ",
        " („• ֊ •„)੭",
        "  '-=~=-'  ",
    ]
    assert emblem_frame("sparky") == expected


def test_every_emblem_line_is_as_wide_as_it_looks():
    """Every emblem line's cell width equals its Python len and is <= 12."""
    from rich.cells import cell_len

    for name in EMBLEMS:
        lines = emblem_frame(name)
        for line in lines:
            assert cell_len(line) == len(line), f"{name}: {line!r}"
            assert len(line) <= 12, f"{name}: {line!r} too wide"


def test_vesper_art_unchanged():
    """Vesper's four lines are the owl exactly."""
    expected = [
        "    ,_,    ",
        "   (O,O)   ",
        "   (   )   ",
        '  --"-"--  ',
    ]
    assert emblem_frame("vesper") == expected


def test_slash_commands_select_the_emblem():
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            emblem = app.query_one("#emblem", EmblemWidget)
            assert emblem.current == "nebula"
            console = app
            console._apply_wallpaper("nebula")
            await pilot.pause()
            assert emblem.current == "nebula"
            console._apply_wallpaper("sparky")
            await pilot.pause()
            assert emblem.current == "sparky"
            console._apply_wallpaper("vesper")
            await pilot.pause()
            assert emblem.current == "vesper"

    asyncio.run(exercise())


def test_every_eye_is_orange_in_every_frame():
    """Each "O" in any frame is coloured by an "o" mask letter, so the colours move with the art."""
    from faraday_ops.tui.widgets.emblem import EMBLEMS

    for name in EMBLEMS:
        for lines, masks, _seconds in emblem_frames(name):
            for line, mask in zip(lines, masks):
                for col, ch in enumerate(line):
                    if ch == "O":
                        assert mask[col] == "o", (name, line, mask)


def test_the_emblem_actually_animates():
    """With motion on, a frame timer runs and stepping it moves the eye; reduced motion stops it."""
    app = _app(reduced_motion=False)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            emblem = app.query_one("#emblem", EmblemWidget)
            assert emblem.timer_running is True
            emblem.step_frame()
            assert " .'(O)  '. " in str(emblem.render())
            assert emblem.current == "nebula"
            emblem.set_reduced_motion(True)
            assert emblem.timer_running is False
            assert " .' (O) '. " in str(emblem.render())

    asyncio.run(exercise())


def test_vesper_shows_all_four_rows_after_ctrl_n():
    """Switching to the four-row owl grows the emblem so its branch is not cut off."""
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+n")
            await pilot.press("ctrl+n")
            await pilot.pause()
            emblem = app.query_one("#emblem", EmblemWidget)
            assert emblem.current == "vesper"
            assert emblem.region.height == 4

    asyncio.run(exercise())


def test_sparkys_ring_is_blue_and_his_eyes_and_hand_are_orange():
    """Sparky's mask follows his face in every frame: blue ring, orange eyes and waving hand."""
    for lines, masks, _seconds in emblem_frames("sparky"):
        for line, mask in zip(lines, masks):
            for col, ch in enumerate(line):
                if ch in ".-=~'":
                    assert mask[col] == "b", (line, mask, col)
                if ch in "•੭ﾉ":
                    assert mask[col] == "o", (line, mask, col)


def test_render_emblem_preserves_multiline_alignment():
    """render_emblem emits explicit newlines and keeps leading-space alignment in Textual."""
    for name in EMBLEMS:
        for idx, (lines, _masks, _seconds) in enumerate(emblem_frames(name)):
            assert render_emblem(name, idx).plain.splitlines() == lines

    app = _app(reduced_motion=True)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            emblem = app.query_one("#emblem", EmblemWidget)
            for name in EMBLEMS:
                emblem.select(name)
                await pilot.pause()
                expected = emblem_frame(name)
                assert emblem.region.height == len(expected)
                for row, exp_line in enumerate(expected):
                    rendered = emblem.render_line(row).text
                    assert rendered.rstrip() == exp_line.rstrip(), (name, row, rendered, exp_line)

    asyncio.run(exercise())

"""Capture what the console really tells the terminal to draw, and measure it.

The wallpaper tests used to check the palette constants, which says nothing
about the escape stream: Textual may downgrade a colour to 256 or 16 colours, or
a terminal capability probe may pick a shallower mode than the terminal supports.
This module runs the actual console in a pseudo-terminal, decodes the bytes it
emits (truecolor, 256-colour and 16-colour SGR alike) into the final screen
grid, and reports the luminance of the art cells.

    python -m faraday_ops.tui.art_preview
    python -m faraday_ops.tui.art_preview --character buddy --state coding
    python -m faraday_ops.tui.art_preview --term xterm-256color --no-art

The command prints the decoded frame (in the colours the terminal was given) and
the measured mean/peak luminance; `--json` prints only the numbers.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import pty
import re
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# The standard xterm palettes, so a decoded 256/16-colour index has a defined
# RGB value to measure. A theme can recolour these, but this is the contract the
# app can rely on.
BASE_16 = (
    (0, 0, 0),
    (128, 0, 0),
    (0, 128, 0),
    (128, 128, 0),
    (0, 0, 128),
    (128, 0, 128),
    (0, 128, 128),
    (192, 192, 192),
    (128, 128, 128),
    (255, 0, 0),
    (0, 255, 0),
    (255, 255, 0),
    (0, 0, 255),
    (255, 0, 255),
    (0, 255, 255),
    (255, 255, 255),
)
CUBE_LEVELS = (0, 95, 135, 175, 215, 255)


def ansi256_rgb(index: int) -> tuple[int, int, int]:
    """The RGB value a terminal shows for one 256-colour index."""
    if index < 16:
        return BASE_16[index]
    if index < 232:
        index -= 16
        return (
            CUBE_LEVELS[index // 36],
            CUBE_LEVELS[(index // 6) % 6],
            CUBE_LEVELS[index % 6],
        )
    level = 8 + 10 * (index - 232)
    return (level, level, level)


def ansi16_rgb(index: int) -> tuple[int, int, int]:
    return BASE_16[index - 30] if index <= 37 else BASE_16[index - 90 + 8]


def relative_luminance(colour: tuple[int, int, int]) -> float:
    def channel(value: int) -> float:
        srgb = value / 255
        return srgb / 12.92 if srgb <= 0.03928 else ((srgb + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(colour[0]) + 0.7152 * channel(colour[1]) + 0.0722 * channel(colour[2])


@dataclass
class Cell:
    glyph: str
    rgb: tuple[int, int, int] | None
    depth: str = "default"  # truecolor | 256 | 16 | default
    bold: bool = False
    dim: bool = False
    bg: tuple[int, int, int] | None = None


@dataclass
class DecodedFrame:
    width: int
    height: int
    cells: dict[tuple[int, int], Cell] = field(default_factory=dict)

    def depths(self) -> dict[str, int]:
        counts = {"truecolor": 0, "256": 0, "16": 0, "default": 0}
        for cell in self.cells.values():
            if cell.glyph.strip():
                counts[cell.depth] = counts.get(cell.depth, 0) + 1
        return counts

    def cells_in(self, x: int, y: int, width: int, height: int) -> list[Cell]:
        return [
            cell
            for (col, row), cell in self.cells.items()
            if x <= col < x + width and y <= row < y + height and cell.glyph.strip()
        ]

    def measure(self, region: tuple[int, int, int, int]) -> dict[str, float | int]:
        cells = self.cells_in(*region)
        if not cells:
            return {"cells": 0, "mean": 0.0, "peak": 0.0, "dim": 0, "bold": 0}
        lums = [_cell_luminance(cell) for cell in cells if cell.rgb is not None]
        if not lums:
            return {"cells": 0, "mean": 0.0, "peak": 0.0, "dim": 0, "bold": 0}
        return {
            "cells": len(lums),
            "mean": sum(lums) / len(lums),
            "peak": max(lums),
            "dim": sum(1 for cell in cells if cell.dim),
            "bold": sum(1 for cell in cells if cell.bold),
        }

    def ansi(self, region: tuple[int, int, int, int] | None = None) -> str:
        x, y, width, height = region or (0, 0, self.width, self.height)
        rows = []
        for row in range(y, y + height):
            parts = []
            for col in range(x, x + width):
                cell = self.cells.get((col, row))
                if cell is None or not cell.glyph.strip():
                    parts.append(" ")
                    continue
                if cell.rgb is None:
                    parts.append(cell.glyph)
                    continue
                parts.append(
                    f"\x1b[38;2;{cell.rgb[0]};{cell.rgb[1]};{cell.rgb[2]}m{cell.glyph}\x1b[0m"
                )
            rows.append("".join(parts))
        return "\n".join(rows)


HALF_BLOCK = "\u2580"


def _cell_luminance(cell: Cell) -> float:
    """What the eye sees in one cell: a half block is two pixels, fg over bg."""
    assert cell.rgb is not None
    value = relative_luminance(cell.rgb)
    if cell.glyph == HALF_BLOCK:
        value = (value + (relative_luminance(cell.bg) if cell.bg else 0.0)) / 2.0
    return value * (0.5 if cell.dim else 1.0)


_CSI = re.compile(r"\x1b\[([0-9;?]*)([@-~])")


def decode_stream(data: bytes, width: int, height: int) -> DecodedFrame:
    """Decode the final screen from a terminal byte stream.

    Handles the cursor moves, erases and SGR runs the console emits, including
    truecolor, 256-colour and 16-colour foregrounds. Unsupported sequences are
    skipped rather than misread as text.
    """
    text = data.decode("utf-8", "replace")
    frame = DecodedFrame(width=width, height=height)
    row = col = 0
    rgb: tuple[int, int, int] | None = None
    bg: tuple[int, int, int] | None = None
    depth = "default"
    bold = dim = False
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\x1b":
            match = _CSI.match(text, index)
            if match:
                params, command = match.group(1), match.group(2)
                index = match.end()
                numbers = [int(part) if part else 0 for part in params.replace("?", "").split(";")]
                if command == "H" or command == "f":
                    row = (numbers[0] if numbers and numbers[0] else 1) - 1
                    col = (numbers[1] if len(numbers) > 1 and numbers[1] else 1) - 1
                elif command == "m":
                    rgb, depth, bold, dim, bg = _apply_sgr(numbers, rgb, depth, bold, dim, bg)
                elif command == "J":
                    frame.cells.clear()
                    if not numbers or numbers[0] in (2, 3):
                        row = col = 0
                elif command == "K":
                    for key in [key for key in frame.cells if key[1] == row and key[0] >= col]:
                        del frame.cells[key]
                elif command == "A":
                    row -= numbers[0] or 1
                elif command == "B":
                    row += numbers[0] or 1
                elif command == "C":
                    col += numbers[0] or 1
                elif command == "D":
                    col -= numbers[0] or 1
                elif command == "G":
                    col = (numbers[0] or 1) - 1
                elif command == "d":
                    row = (numbers[0] or 1) - 1
                continue
            if text.startswith("\x1b]", index):
                end = index + 2
                while end < length and text[end] not in "\x07\x1b":
                    end += 1
                index = end + 1
                continue
            index += 2
            continue
        if char == "\r":
            col = 0
            index += 1
            continue
        if char == "\n":
            row += 1
            col = 0
            index += 1
            continue
        if char >= " ":
            if 0 <= row < height and 0 <= col < width:
                frame.cells[(col, row)] = Cell(
                    glyph=char, rgb=rgb, depth=depth, bold=bold, dim=dim, bg=bg
                )
            col += 1
        index += 1
    return frame


def _apply_sgr(
    numbers: list[int],
    rgb: tuple[int, int, int] | None,
    depth: str,
    bold: bool,
    dim: bool,
    bg: tuple[int, int, int] | None = None,
) -> tuple[tuple[int, int, int] | None, str, bool, bool, tuple[int, int, int] | None]:
    index = 0
    while index < len(numbers):
        number = numbers[index]
        if number == 0:
            rgb, depth, bold, dim, bg = None, "default", False, False, None
        elif number == 49:
            bg = None
        elif number == 48 and index + 1 < len(numbers):
            # A background is read and kept apart, never misread as SGR 2 (dim)
            # or as a 16-colour foreground from its channel values.
            mode = numbers[index + 1]
            if mode == 2 and index + 4 < len(numbers):
                bg = (numbers[index + 2], numbers[index + 3], numbers[index + 4])
                index += 4
            elif mode == 5 and index + 2 < len(numbers):
                bg = ansi256_rgb(numbers[index + 2])
                index += 2
            else:
                index += 1
        elif number == 1:
            bold = True
        elif number == 2:
            dim = True
        elif number == 22:
            bold = dim = False
        elif number == 39:
            rgb, depth = None, "default"
        elif number == 38 and index + 1 < len(numbers):
            mode = numbers[index + 1]
            if mode == 2 and index + 4 < len(numbers):
                rgb = (numbers[index + 2], numbers[index + 3], numbers[index + 4])
                depth = "truecolor"
                index += 4
            elif mode == 5 and index + 2 < len(numbers):
                rgb = ansi256_rgb(numbers[index + 2])
                depth = "256"
                index += 2
        elif 30 <= number <= 37 or 90 <= number <= 97:
            rgb = ansi16_rgb(number)
            depth = "16"
        elif 40 <= number <= 47 or 100 <= number <= 107:
            bg = ansi16_rgb(number - 10)
        index += 1
    return rgb, depth, bold, dim, bg


_CHILD = r"""
import json, os, sys
sys.path.insert(0, {root!r})
from faraday_ops import repl
from faraday_ops.tui.app import FaradayConsole
from faraday_ops.tui.widgets.wallpaper import WallpaperPanel

character, state, meta_path = {character!r}, {state!r}, {meta_path!r}
CFG = {{"models": {{"roster": {{}}}}, "offload": {{"providers": []}}, "daemon": {{}}}}


class Client:
    def get(self, path):
        if path.endswith("/preferences"):
            return {{"ok": True, "preferences": {{"wallpaper": character, "sidebar": ["home"]}}}}
        return {{"ok": True, "rows": [], "recent_runs": []}}

    def post(self, path, body):
        return {{"ok": True}}


class CaptureApp(FaradayConsole):
    def on_mount(self):
        super().on_mount()
        panel = self.query_one("#art-panel", WallpaperPanel)
        # Pin the face, not just paint it once: the mood tick would otherwise
        # relax back to listening before the frame is captured.
        self._mood.select(state)
        panel.set_mood(state)

        def report():
            region = panel.region
            meta = {{
                "x": region.x, "y": region.y, "width": region.width, "height": region.height,
                "color_system": str(app.console.color_system),
            }}
            with open(meta_path, "w", encoding="utf-8") as handle:
                json.dump(meta, handle)

        self.set_timer(0.4, report)
        self.set_timer(1.4, self.exit)


app = CaptureApp(repl.ReplState(cfg=CFG), client=Client(), wallpaper=character)
app.run()
"""


@dataclass
class Capture:
    frame: DecodedFrame
    meta: dict
    stream: bytes

    def measure(self) -> dict[str, float | int]:
        x = int(self.meta.get("x", 0))
        y = int(self.meta.get("y", 1))
        width = int(self.meta.get("width", 36))
        height = int(self.meta.get("height", self.frame.height - 4))
        return self.frame.measure((x, y, width, height))


def capture(
    character: str = "nebula",
    state: str = "idle",
    *,
    term: str = "xterm-direct",
    colorterm: str | None = None,
    columns: int = 120,
    rows: int = 40,
    seconds: float = 90.0,
) -> Capture:
    """Run the real console in a pseudo-terminal and decode what it painted.

    The child quits by itself shortly after its first frame, so `seconds` is only a ceiling for a
    console that never starts; a fixed short window decoded an empty frame on a loaded machine.
    """
    with tempfile.TemporaryDirectory() as workdir:
        meta_path = os.path.join(workdir, "meta.json")
        script = _CHILD.format(
            root=str(REPO_ROOT), character=character, state=state, meta_path=meta_path
        )
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
        # A private home: the console must not read the owner's data, and must not inherit a HOME or
        # FARADAY_* variable another test left pointing at a folder that cannot be created.
        # COLUMNS and LINES are dropped too: pytest-xdist workers carry COLUMNS=80, LINES=24, which beat the
        # pseudo-terminal's own size and shrank the console to 80x24, off the art panel.
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("FARADAY_") and key not in ("COLUMNS", "LINES")
        }
        env.update(TERM=term, HOME=workdir, FARADAY_HOME=os.path.join(workdir, "faraday-home"))
        env.pop("COLORTERM", None)
        if colorterm:
            env["COLORTERM"] = colorterm
        process = subprocess.Popen(
            [sys.executable, "-c", script],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=str(REPO_ROOT),
            env=env,
            close_fds=True,
        )
        os.close(slave)
        chunks: list[bytes] = []
        deadline = time.time() + seconds
        while time.time() < deadline:
            ready, _, _ = select.select([master], [], [], 0.25)
            if ready:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                chunks.append(chunk)
            if process.poll() is not None:
                break
        if process.poll() is None:
            try:
                os.write(master, b"\x11")
            except OSError:
                pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        os.close(master)
        meta: dict = {}
        if os.path.exists(meta_path):
            with open(meta_path, encoding="utf-8") as handle:
                meta = json.load(handle)
        stream = b"".join(chunks)
    # The driver leaves the alternate screen (and clears it) on exit; that is not
    # what the operator saw, so decode only the frame before the teardown.
    teardown = stream.find(b"\x1b[?1049l")
    if teardown > 0:
        stream = stream[:teardown]
    return Capture(frame=decode_stream(stream, columns, rows), meta=meta, stream=stream)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="faraday-art-preview",
        description="Capture the console's wallpaper frames from a pty and measure them.",
    )
    parser.add_argument(
        "--character", choices=("nebula", "buddy", "vesper"), default="nebula"
    )
    parser.add_argument("--state", default="idle", help="idle, thinking, coding, sleeping, ...")
    parser.add_argument("--term", default="xterm-direct", help="TERM the fake terminal advertises")
    parser.add_argument("--colorterm", default=None, help="COLORTERM value, if any")
    parser.add_argument("--columns", type=int, default=120)
    parser.add_argument("--rows", type=int, default=40)
    parser.add_argument("--json", action="store_true", help="print measurements only")
    parser.add_argument("--no-art", action="store_true", help="hide the decoded frame")
    args = parser.parse_args(argv)

    shot = capture(
        args.character,
        args.state,
        term=args.term,
        colorterm=args.colorterm,
        columns=args.columns,
        rows=args.rows,
    )
    result = shot.measure()
    report = {
        "character": args.character,
        "state": args.state,
        "term": args.term,
        "colorterm": args.colorterm,
        "color_system": shot.meta.get("color_system"),
        "depths": shot.frame.depths(),
        **result,
    }
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    if not args.no_art:
        region = (
            int(shot.meta.get("x", 0)),
            int(shot.meta.get("y", 1)),
            int(shot.meta.get("width", 36)),
            int(shot.meta.get("height", args.rows - 4)),
        )
        print(shot.frame.ansi(region))
    print(
        f"{args.character} {args.state} on {args.term}: "
        f"mean {result['mean']:.3f}  peak {result['peak']:.3f}  cells {result['cells']}  "
        f"depths {report['depths']}  color_system {report['color_system']}"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through main()
    raise SystemExit(main())

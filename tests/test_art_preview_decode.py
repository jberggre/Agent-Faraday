"""The escape decoder reads background colours instead of misreading them."""

from __future__ import annotations

from faraday_ops.tui import art_preview


def test_a_truecolor_background_is_not_read_as_dim_or_a_foreground():
    data = b"\x1b[38;2;200;100;50m\x1b[48;2;2;31;90m\xe2\x96\x80"
    frame = art_preview.decode_stream(data, 4, 1)
    cell = frame.cells[(0, 0)]
    assert cell.dim is False
    assert cell.rgb == (200, 100, 50)
    assert cell.bg == (2, 31, 90)


def test_a_half_block_is_measured_as_both_of_its_pixels():
    data = b"\x1b[38;2;255;255;255m\x1b[48;2;0;0;0m\xe2\x96\x80"
    frame = art_preview.decode_stream(data, 4, 1)
    measured = frame.measure((0, 0, 4, 1))
    assert 0.45 <= measured["mean"] <= 0.55, measured


def test_default_background_resets():
    data = b"\x1b[48;2;9;9;9m\x1b[49mx"
    frame = art_preview.decode_stream(data, 4, 1)
    assert frame.cells[(0, 0)].bg is None

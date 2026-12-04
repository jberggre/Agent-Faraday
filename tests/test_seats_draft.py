"""Tests for faraday_ops/workbench/seats_draft.py — line-scan seat editing."""
from __future__ import annotations

import pytest

from faraday_ops.workbench.seats_draft import (
    SeatsDraftError,
    set_seat,
    add_seat,
    set_images_order,
)


# ── sample text that mirrors the real config.yaml seats block ──────────────

SAMPLE = """\
seats:
  chat_providers:
    local: {provider: ollama, model: gemma4:12b}
  seats:
    dispatcher: {chat: ["chat:local-dispatcher"], delegate: ["cli:opencode-zen"]}
    architect: {chat: ["chat:local-architect"], delegate: ["cli:antigravity"]}
    builder: {chat: ["chat:local-builder"], delegate: ["cli:opencode-zen", "cli:copilot", "cli:opencode"]}
    vision: {chat: ["chat:local-vision"], vision: true, delegate: ["cli:antigravity"]}
  presets:
    auto: [dispatcher, builder]
"""

SAMPLE_WITH_IMAGES = """\
seats:
  chat_providers:
    local: {provider: ollama, model: gemma4:12b}
  seats:
    dispatcher: {chat: ["chat:local-dispatcher"], delegate: ["cli:opencode-zen"]}
    architect: {chat: ["chat:local-architect"], delegate: ["cli:antigravity"]}
    builder: {chat: ["chat:local-builder"], delegate: ["cli:opencode-zen", "cli:copilot", "cli:opencode"]}
    vision: {chat: ["chat:local-vision"], vision: true, delegate: ["cli:antigravity"]}
  presets:
    auto: [dispatcher, builder]

images:
  order: []
  providers: {}
"""


# ── Step 1 tests (all expected to FAIL until implementation) ──────────────

def test_set_seat_reorders_delegate_only():
    """Re-ordering `delegate` for `builder` changes only that line."""
    result = set_seat(SAMPLE, "builder", delegate=["cli:copilot", "cli:opencode-zen"])
    # Every line other than the builder line must be byte-for-byte identical.
    orig_lines = SAMPLE.splitlines(keepends=True)
    res_lines = result.splitlines(keepends=True)
    assert len(res_lines) == len(orig_lines), "line count must not change"
    for i, (o, r) in enumerate(zip(orig_lines, res_lines)):
        if o.startswith("    builder:"):
            # The builder line itself changed — that's expected.
            continue
        assert o == r, f"Line {i} differs:\n  orig: {o!r}\n  got:  {r!r}"


def test_set_seat_preserves_vision_key():
    """`vision: true` survives a set_seat on a different seat."""
    result = set_seat(SAMPLE, "builder", delegate=["cli:x"])
    assert "vision: true" in result


def test_set_seat_unknown_seat_raises():
    """An unknown seat name raises SeatsDraftError."""
    with pytest.raises(SeatsDraftError):
        set_seat(SAMPLE, "nonexistent")


def test_set_seat_non_flow_style_raises():
    """A seat whose line is not a single flow-style map raises."""
    bad = SAMPLE.replace("builder: {", "builder:\n  chat: []\n  delegate: []", 1)
    with pytest.raises(SeatsDraftError):
        set_seat(bad, "builder")


def test_add_seat_inserts_one_line():
    """add_seat inserts a new seat line after the last existing seat."""
    result = add_seat(SAMPLE, "tester", chat=["chat:local"], delegate=["cli:x"])
    assert result.count("tester:") == 1
    # It must appear after the previous last seat (vision).
    lines = result.splitlines()
    vision_idx = next(i for i, line in enumerate(lines) if "vision:" in line)
    tester_idx = next(i for i, line in enumerate(lines) if "tester:" in line)
    assert tester_idx > vision_idx


def test_add_seat_round_trip_yaml():
    """A round trip through yaml.safe_load gives the new lists."""
    import yaml
    result = add_seat(SAMPLE, "tester", chat=["local"], delegate=["x"])
    parsed = yaml.safe_load(result)
    seats_block = parsed["seats"]["seats"]
    assert seats_block["tester"]["chat"] == ["chat:local"]
    assert seats_block["tester"]["delegate"] == ["cli:x"]


def test_set_seat_round_trip_yaml():
    """set_seat round-trip through yaml.safe_load gives the new lists."""
    import yaml
    result = set_seat(SAMPLE, "builder", delegate=["copilot", "opencode-zen"])
    parsed = yaml.safe_load(result)
    seats_block = parsed["seats"]["seats"]
    assert seats_block["builder"]["delegate"] == ["cli:copilot", "cli:opencode-zen"]


# ── set_images_order tests ─────────────────────────────────────────────────

def test_set_images_order_rewrites_one_line():
    """Only the `order:` line inside images: changes."""
    result = set_images_order(SAMPLE_WITH_IMAGES, ["flux", "sora"])
    orig_lines = SAMPLE_WITH_IMAGES.splitlines(keepends=True)
    res_lines = result.splitlines(keepends=True)
    assert len(res_lines) == len(orig_lines)
    for i, (o, r) in enumerate(zip(orig_lines, res_lines)):
        if "order:" in o and o.strip().startswith("order:"):
            continue
        assert o == r, f"Line {i} differs:\n  orig: {o!r}\n  got:  {r!r}"


def test_set_images_order_empty_list():
    """An empty list writes `order: []`."""
    result = set_images_order(SAMPLE_WITH_IMAGES, [])
    assert "order: []" in result


def test_set_images_order_round_trip_yaml():
    """A round trip through yaml.safe_load gives the new order."""
    import yaml
    result = set_images_order(SAMPLE_WITH_IMAGES, ["flux", "sora"])
    parsed = yaml.safe_load(result)
    assert parsed["images"]["order"] == ["flux", "sora"]


def test_set_images_order_no_images_block_raises():
    """Text without an images block raises SeatsDraftError."""
    with pytest.raises(SeatsDraftError):
        set_images_order(SAMPLE, ["flux"])

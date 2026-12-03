"""A text-only message goes to a text seat; only an image the owner shows goes to the vision seat."""
from __future__ import annotations

import pytest

from faraday_ops import config as config_mod
from faraday_ops import seats


def _resolve(prompt, **kw):
    return seats.resolve(config_mod.load(), route="auto", prompt=prompt, **kw)


# Measured 2026-12-03: model-building prompts that only NAME the picture to be made went to the vision model.
@pytest.mark.parametrize(
    "prompt",
    [
        "Build snowflake.scad and render a preview to snowflake.png",
        'Make a model, then write "-o", "Christmas/snow/snow.png", "--render" into the script',
        "Create the file Christmas/snow/snow.png with model_build and put the STL beside it",
        "Export menorah.jpg when it is done",
    ],
)
def test_naming_an_image_file_to_make_is_not_showing_an_image(prompt):
    result = _resolve(prompt)
    assert result.vision_input is False
    assert result.seat != "vision"


def test_a_text_only_build_prompt_resolves_to_the_builder_seat():
    result = _resolve("Build a snowflake ornament in OpenSCAD and render a preview to snowflake.png")
    assert result.seat == "builder"


@pytest.mark.parametrize(
    "prompt",
    [
        "Fix the layout.\n[Attached image: .faraday_attachments/shot.png — inspect with fs_view_image]",
        "look at ./pictures/photo.PNG",
        "what is in screenshot.png?",
        "see model.png",
    ],
)
def test_an_attached_or_looked_at_image_still_goes_to_the_vision_seat(prompt):
    result = _resolve(prompt)
    assert result.vision_input is True and result.seat == "vision"


def test_the_caller_can_still_say_an_image_is_there():
    assert _resolve("plain words", image_hint=True).vision_input is True

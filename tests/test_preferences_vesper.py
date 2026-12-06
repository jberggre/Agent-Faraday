"""The console saves the Linux background face as a preference; the server has to accept every face."""
from __future__ import annotations

import pytest

from faraday_ops.workbench.store import StoreError, validate_preferences


@pytest.mark.parametrize("face", ["off", "nebula", "sparky", "vesper", "bare"])
def test_every_face_is_a_valid_wallpaper_preference(face):
    assert validate_preferences({"wallpaper": face})["wallpaper"] == face


def test_anything_else_is_refused_with_the_full_list():
    with pytest.raises(StoreError, match="off, nebula, sparky, vesper or bare"):
        validate_preferences({"wallpaper": "video"})

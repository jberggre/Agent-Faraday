"""Generated pictures: the readiness check must not depend on a live browser."""
from __future__ import annotations
import asyncio
import inspect

import pytest

pytest.importorskip("playwright", reason="app_wrapper extra is optional")

from app_wrapper.drivers import _web_common


class FakeImage:
    """A Locator that records how evaluate was called and what it answers."""

    def __init__(self, decoded: bool | Exception = True) -> None:
        self.decoded = decoded
        self.calls: list[tuple[str, object]] = []

    async def evaluate(self, expression: str, arg: object = None) -> object:
        self.calls.append((expression, arg))
        if isinstance(self.decoded, Exception):
            raise self.decoded
        return self.decoded


def test_every_readiness_expression_passes_its_floor_as_an_argument() -> None:
    """Playwright rejects `arguments` inside evaluate, which made every image look unready.

    This reads the module rather than calling a helper, so it also guards the expression if
    the helper is ever inlined again.
    """
    source = inspect.getsource(_web_common)
    expressions = [line.strip() for line in source.splitlines() if "el.complete" in line]
    assert expressions, "the readiness probe disappeared"
    for expression in expressions:
        assert "arguments" not in expression, expression


def test_readiness_passes_the_floor_as_a_real_argument() -> None:
    img = FakeImage(decoded=True)
    assert asyncio.run(_web_common._is_decoded(img, 256)) is True
    expression, floor = img.calls[0]
    assert "arguments" not in expression
    assert floor == 256


def test_an_image_that_is_not_decoded_yet_is_not_ready() -> None:
    assert asyncio.run(_web_common._is_decoded(FakeImage(decoded=False), 256)) is False


def test_a_detached_image_is_not_ready_rather_than_an_error() -> None:
    assert asyncio.run(_web_common._is_decoded(FakeImage(decoded=RuntimeError("detached")), 256)) is False

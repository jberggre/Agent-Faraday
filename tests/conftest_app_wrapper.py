"""Included by tests/conftest.py: the app_wrapper extra is optional.

The routing dispatcher and its drivers import httpx and pydantic, which ship with the
app_wrapper extra and are not in requirements-dev.txt. A machine without the extra must
still run the rest of the suite, so that one module is skipped there rather than failing
collection. CI installs the requirements as written, so this guard is what keeps the
shared gate green on a runner that has no httpx.
"""
from __future__ import annotations

import importlib.util

REQUIRED = ("httpx", "pydantic")


def unavailable() -> list[str]:
    """Test modules this machine cannot import, by file name."""
    if all(importlib.util.find_spec(name) is not None for name in REQUIRED):
        return []
    return ["test_gateway_model_routing.py"]

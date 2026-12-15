"""Included by tests/conftest.py: the app_wrapper extra is optional.

The routing dispatcher and its drivers import httpx, pydantic and playwright, which ship with the
app_wrapper extra and are not in requirements-dev.txt. A machine without the extra must still run
the rest of the suite, so a module that imports one of those packages is skipped there rather than
failing collection. CI installs the requirements as written, which is exactly the machine this
guard is for.
"""
from __future__ import annotations
import importlib.util

# Each optional package, and the test modules whose import of it is unsafe without it.
_NEEDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "httpx",
        (
            "test_gateway_model_routing.py",
        ),
    ),
    (
        "pydantic",
        (
            "test_gateway_model_routing.py",
        ),
    ),
    (
        "playwright",
        (
            "test_web_common_images.py",
            # Reaches the dispatcher through app_wrapper.mcp_server, which imports Playwright.
            "test_probe_images.py",
        ),
    ),
)


def unavailable() -> list[str]:
    """Test modules this machine cannot import, by file name."""
    missing: list[str] = []
    for package, modules in _NEEDS:
        if importlib.util.find_spec(package) is not None:
            continue
        missing.extend(name for name in modules if name not in missing)
    return missing

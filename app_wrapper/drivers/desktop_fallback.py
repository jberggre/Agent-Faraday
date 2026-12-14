"""AT-SPI2 / ydotool native Ubuntu desktop app wrapper stub (approval-gated)."""
from __future__ import annotations

import importlib.util
import shutil
import time

from app_wrapper.drivers.base import BaseAppDriver, WrapperErrorCode, WrapperResult


def _probe_native_backends() -> tuple[bool, bool]:
    atspi_ok = importlib.util.find_spec("pyatspi") is not None
    ydotool_ok = shutil.which("ydotool") is not None
    return atspi_ok, ydotool_ok


class DesktopFallbackDriver(BaseAppDriver):
    """Interface stub for driving native Ubuntu desktop apps via AT-SPI2 + ydotool."""

    requires_approval: bool = True

    async def health_check(self) -> bool:
        atspi_ok, ydotool_ok = _probe_native_backends()
        return atspi_ok or ydotool_ok

    async def run(
        self,
        prompt: str,
        action: str = "gui_automation",
        session_mode: str = "ephemeral",
    ) -> WrapperResult:
        del prompt, session_mode
        t0 = time.monotonic()
        atspi_ok, ydotool_ok = _probe_native_backends()
        return WrapperResult(
            app="desktop_native",
            error_code=WrapperErrorCode.UNKNOWN,
            error_message=(
                "DesktopFallbackDriver is an unimplemented native GUI stub; "
                f"atspi_available={atspi_ok}, ydotool_available={ydotool_ok}."
            ),
            elapsed_ms=int((time.monotonic() - t0) * 1000),
            metadata={
                "action": action,
                "requires_approval": True,
                "atspi_available": atspi_ok,
                "ydotool_available": ydotool_ok,
            },
        )

"""Launch the Faraday App in a browser's chromeless app mode when available."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from collections.abc import Callable

APP_PATH = "app.html"


def find_chromeless_browser(
    which: Callable[[str], str | None] = shutil.which,
    platform: str = sys.platform,
    exists: Callable[[str], bool] = os.path.exists,
) -> list[str] | None:
    """Return the argv prefix for the first installed Chrome- or Edge-based browser."""
    for executable in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
        "msedge",
    ):
        path = which(executable)
        if path:
            return [path]

    if platform == "darwin":
        candidates = (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        )
    elif platform.startswith("win"):
        candidates = (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        )
    else:
        candidates = ()

    for path in candidates:
        if exists(path):
            return [path]
    return None


def open_app(
    url: str,
    *,
    find: Callable[[], list[str] | None] = find_chromeless_browser,
    popen: Callable[..., object] = subprocess.Popen,
    open_browser: Callable[[str], bool] = webbrowser.open,
) -> str:
    """Open the App as a detached browser app, falling back to the default browser."""
    browser = find()
    if browser:
        try:
            popen(
                browser + [f"--app={url}"],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass
        else:
            return "chromeless"
    return "browser" if open_browser(url) else "none"

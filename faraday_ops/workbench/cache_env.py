"""Where tool caches go: a temp folder, not the workspace.

HOME is the workspace so the real home stays private, which would make
programs that cache under $HOME/.cache (fontconfig, matplotlib, pip) write
`.cache/` into the workspace. Inside the sandbox /tmp is a private tmpfs.
"""
from __future__ import annotations

import os
import tempfile


def cache_env() -> dict[str, str]:
    root = os.path.join(tempfile.gettempdir(), "faraday-cache")
    return {"XDG_CACHE_HOME": root, "MPLCONFIGDIR": os.path.join(root, "matplotlib")}

"""The live control plane: a Textual app over `faraday_ops.state_view`.

Importing this package must not require Textual. `app` is imported by the CLI
only when the dashboard is actually started, so a headless hub can still run the
daemon, the REPL and the suite without a terminal-UI dependency installed.
"""
from __future__ import annotations

__all__ = ["ipc"]

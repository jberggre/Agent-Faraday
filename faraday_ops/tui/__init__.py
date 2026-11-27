"""Faraday Console package.

The console is :mod:`faraday_ops.tui.app`, and bare ``faraday`` starts it. The
pre-redesign harness is kept at :mod:`faraday_ops.tui.legacy` and is reachable
only as ``LegacyFaradayTUI`` / ``legacy_run*``.

The package used to re-export ``FaradayTUI`` as the legacy class. That alias
outlived its purpose: it was a compatibility shim for callers that predated the
redesign, and it quietly handed every importer the 555-line old screen even
after the new console passed its own tests. ``FaradayTUI`` is now the new
console, and the legacy class must be named explicitly.
"""
from __future__ import annotations

from .. import repl as repl_mod
from ..nebula_panel import NebulaPanel
from .app import FaradayConsole, FaradayTUI, run, run_if_interactive
from .legacy import FaradayTUI as LegacyFaradayTUI
from .legacy import run as legacy_run
from .legacy import run_if_interactive as legacy_run_if_interactive

__all__ = [
    "FaradayConsole",
    "FaradayTUI",
    "LegacyFaradayTUI",
    "NebulaPanel",
    "legacy_run",
    "legacy_run_if_interactive",
    "repl_mod",
    "run",
    "run_if_interactive",
]

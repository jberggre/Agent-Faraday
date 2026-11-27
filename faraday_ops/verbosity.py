"""One verbosity decision for the whole CLI, like `color`.

`--quiet` suppresses informational notices, progress and next-step hints on
stderr. It never suppresses a command's primary stdout result and never
suppresses an error: those stay exactly as they are.

`--verbose` adds diagnostic detail on stderr only; stdout is byte-identical to
a run without the flag.

When both are given, quiet wins: the operator asked for less noise, and verbose
must not override that.
"""
from __future__ import annotations

import sys

_quiet = False
_verbose = False


def configure(quiet: bool = False, verbose: bool = False) -> None:
    global _quiet, _verbose
    _quiet = bool(quiet)
    _verbose = bool(verbose) and not _quiet


def quiet() -> bool:
    return _quiet


def verbose() -> bool:
    return _verbose


def info(message: str) -> None:
    """An informational notice: printed unless quiet, never an error."""
    if not _quiet:
        print(message, file=sys.stderr)


def detail(message: str) -> None:
    """Diagnostic detail: printed only with verbose, always on stderr."""
    if _verbose:
        print(message, file=sys.stderr)

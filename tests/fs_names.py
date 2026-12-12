"""Whether a folder's filesystem stores file names that are not UTF-8.

ext4 stores any bytes; APFS on macOS refuses such a name with EILSEQ, so a test about
non-UTF-8 names cannot set up its file there.
"""
from __future__ import annotations

import os
from pathlib import Path

SKIP_REASON = "this filesystem refuses file names that are not UTF-8 (APFS does)"


def accepts_non_utf8_names(folder: Path) -> bool:
    probe = os.fsencode(folder) + b"/fs-probe-\xe9"
    try:
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        return False
    os.close(fd)
    os.unlink(probe)
    return True


def ignores_case(folder: Path) -> bool:
    """True when `Projects` and `projects` name one folder here (APFS and NTFS by default)."""
    probe = Path(folder) / "fs-Case-Probe"
    probe.mkdir()
    try:
        return (Path(folder) / "fs-case-probe").exists()
    finally:
        probe.rmdir()

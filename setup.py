"""Build hook that stages runtime assets into `faraday_ops/_bundled` for wheel builds."""
from __future__ import annotations

import sys
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py as _build_py


class BuildPy(_build_py):
    """Copy runtime asset groups into `build_lib/faraday_ops/_bundled` for non-editable builds."""

    def run(self) -> None:
        super().run()
        if not getattr(self, "editable_mode", False):
            root = str(Path(__file__).resolve().parent)
            if root not in sys.path:
                sys.path.insert(0, root)
            from faraday_ops.resources import stage_bundled

            stage_bundled(Path(self.build_lib) / "faraday_ops" / "_bundled")


setup(cmdclass={"build_py": BuildPy})

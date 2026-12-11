"""Tests for path confinement in faraday_ops/citations.py.

Every test writes only under tmp_path and must pass when run twice in a row.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from faraday_ops.citations import check

SOURCE = "def alpha():\n    return 1\n"


def _report(path: str) -> str:
    return f"""### F1 — alpha exists · {path}:1 · S · read

Quote:
```python
def alpha():
```
"""


def _setup(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.py").write_text(SOURCE, encoding="utf-8")
    (tmp_path / "outside.py").write_text(SOURCE, encoding="utf-8")
    return root


def test_an_absolute_path_is_outside_the_folder(tmp_path: Path) -> None:
    root = _setup(tmp_path)
    outside = tmp_path / "outside.py"
    findings, unverified, probs = check(_report(str(outside)), root)
    assert len(findings) == 0
    assert len(unverified) == 1
    assert probs == [f"F1: {outside} is outside the folder"]


def test_a_dotdot_path_is_outside_the_folder(tmp_path: Path) -> None:
    root = _setup(tmp_path)
    findings, unverified, probs = check(_report("../outside.py"), root)
    assert len(findings) == 0
    assert len(unverified) == 1
    assert probs == ["F1: ../outside.py is outside the folder"]


def test_a_symlink_out_of_the_folder_is_outside(tmp_path: Path) -> None:
    root = _setup(tmp_path)
    try:
        os.symlink(tmp_path / "outside.py", root / "link.py")
    except OSError:
        pytest.skip("symlinks not supported on this filesystem")
    findings, unverified, probs = check(_report("link.py"), root)
    assert len(findings) == 0
    assert len(unverified) == 1
    assert probs == ["F1: link.py is outside the folder"]


def test_a_path_inside_the_folder_is_still_verified(tmp_path: Path) -> None:
    root = _setup(tmp_path)
    findings, unverified, probs = check(_report("a.py"), root)
    assert len(findings) == 1
    assert len(unverified) == 0
    assert probs == []
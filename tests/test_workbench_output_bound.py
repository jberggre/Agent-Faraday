from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

from faraday_ops import session
from faraday_ops.workbench.procs import BoundedCapture
from faraday_ops.workbench.tools import ToolContext, ToolRegistry


def test_a_capture_keeps_only_its_head_and_tail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stream = io.BytesIO(b'x' * 50_000_000)
    capture = BoundedCapture(stream, head_bytes=1000, tail_bytes=1000)
    capture.wait(5)
    data, dropped = capture.result()
    assert len(data) <= 2000
    assert dropped == 50_000_000 - len(data)


def test_a_command_printing_fifty_megabytes_returns_a_bounded_cut_output(tmp_path: Path) -> None:
    root = tmp_path / "work"
    root.mkdir()
    owner_session = session.Session(perms="manual")
    ctx = ToolContext(root, owner_session, timeout_s=60)
    result = ToolRegistry().call(
        'shell_run',
        {'argv': [sys.executable, '-c', "import sys; sys.stdout.write('x' * 50_000_000)"]},
        ctx,
    )
    assert result.ok
    assert result.truncated
    assert len(result.output) <= ctx.max_output
    assert 'bytes dropped' in result.output

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any


from faraday_ops import session
from faraday_ops.workbench.tools import ToolContext, ToolRegistry


def test_a_fifo_in_the_workspace_is_skipped(tmp_path: Path) -> None:
    root = tmp_path / 'work'
    root.mkdir()
    (root / 'a.txt').write_text('a needle here\n')
    os.mkfifo(root / 'pipe')
    ctx = ToolContext(root, session.Session(perms='manual'))
    results: list[Any] = []

    def run_search():
        result = ToolRegistry().call('fs_search', {'query': 'needle'}, ctx)
        results.append(result)

    thread = threading.Thread(target=run_search, daemon=True)
    thread.start()
    thread.join(10)
    assert not thread.is_alive()
    assert results[0].ok
    assert 'a.txt' in results[0].output

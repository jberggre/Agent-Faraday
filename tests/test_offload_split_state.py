"""The state helpers moved out of offload.py into offload_state.py, byte for byte."""
from __future__ import annotations

import ast
from pathlib import Path

from faraday_ops import offload, offload_state

MOVED = [
    "QUOTA_RE",
    "RETRY_MS_RE",
    "RETRY_IN_RE",
    "AUTH_PATTERNS",
    "LOGIN_RETRY_S",
    "AUTH_SCAN_MAX_CHARS",
    "AUTH_SECRET_RE",
    "state_path",
    "load_state",
    "save_state",
    "quota_retry_after_s",
    "_auth_failure_line",
    "looks_rate_limited",
    "_cooldown_remaining",
    "_siblings",
    "_rest_siblings",
    "record_outcome",
    "_login_lapsed",
    "provider_health",
]


def _top_level_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            names.add(node.targets[0].id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_the_moved_names_live_in_state():
    state_names = _top_level_names(Path(offload_state.__file__))
    offload_names = _top_level_names(Path(offload.__file__))
    for name in MOVED:
        assert getattr(offload, name) is getattr(offload_state, name), name
        assert name in state_names, name
        assert name not in offload_names, name


def test_state_does_not_import_offload():
    tree = ast.parse(Path(offload_state.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "faraday_ops.offload" and alias.name != "offload", alias.name
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "faraday_ops.offload", node.module
            assert node.module != "offload", node.module
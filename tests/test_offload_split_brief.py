"""The brief-file helpers moved from offload.py into offload_brief.py, byte for byte."""
from __future__ import annotations

import ast
from pathlib import Path

import faraday_ops.offload as offload
import faraday_ops.offload_brief as offload_brief

MOVED = [
    "BLOCKER_RE",
    "_brief_cfg",
    "_brief_enabled",
    "_brief_keep",
    "_validate_prompt",
    "brief_text",
    "_brief_subdir",
    "write_brief",
    "_discard_brief",
    "_brief_lines",
    "find_blocker",
]

BRIEF_FILE = Path(offload_brief.__file__)
OFFLOAD_FILE = Path(offload.__file__)


def _top_level_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_the_moved_names_live_in_brief() -> None:
    in_brief = _top_level_names(BRIEF_FILE)
    in_offload = _top_level_names(OFFLOAD_FILE)
    for name in MOVED:
        assert getattr(offload, name) is getattr(offload_brief, name), name
        assert name in in_brief, name
        assert name not in in_offload, name


def test_brief_does_not_import_offload() -> None:
    tree = ast.parse(BRIEF_FILE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "faraday_ops.offload", alias.name
                assert alias.name != "offload", alias.name
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "faraday_ops.offload", node.module
            assert node.module != "offload", node.module
            for alias in node.names:
                assert alias.name != "offload", alias.name
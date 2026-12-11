"""The process helpers moved out of offload.py into offload_proc.py, byte for byte."""
from __future__ import annotations

import ast
from pathlib import Path

from faraday_ops import offload, offload_proc

MOVED = [
    "BRIEF_INSTRUCTION",
    "ANSI_RE",
    "OSC_RE",
    "STDOUT_HEAD",
    "STDERR_TAIL",
    "TRANSIENT_RE",
    "_MODEL_GONE",
    "_transcript_stamp",
    "_truncate",
    "_is_windows",
    "_kill",
    "_write_transcript",
    "_clean_tty",
    "_set_winsize",
    "_flatten",
    "_tty_prompt",
    "_tty_blocker",
    "_absorb_usage_file",
    "_complete_batch",
    "_pump_fd",
    "_giving_up",
    "_is_transient",
    "_empty_result",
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


def test_the_moved_names_live_in_proc():
    proc_names = _top_level_names(Path(offload_proc.__file__))
    offload_names = _top_level_names(Path(offload.__file__))
    for name in MOVED:
        assert getattr(offload, name) is getattr(offload_proc, name), name
        assert name in proc_names, name
        assert name not in offload_names, name


def test_proc_does_not_import_offload():
    tree = ast.parse(Path(offload_proc.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "faraday_ops.offload" and alias.name != "offload", alias.name
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "faraday_ops.offload", node.module
            assert node.module != "offload", node.module
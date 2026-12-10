"""The env helpers moved out of offload.py stay reachable through both names."""
from __future__ import annotations

import ast
from pathlib import Path

import faraday_ops.offload as offload
import faraday_ops.offload_env as offload_env

MOVED_NAMES = (
    "REPO_ROOT",
    "DEFAULT_SECRETS_FILE",
    "BASE_ENV",
    "_cwd_roots",
    "resolve_cwd",
    "safe_env",
    "secrets_path",
    "read_secrets",
    "missing_env",
)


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


def test_the_moved_names_live_in_env() -> None:
    env_names = _top_level_names(Path(offload_env.__file__))
    offload_names = _top_level_names(Path(offload.__file__))
    for name in MOVED_NAMES:
        assert getattr(offload, name) is getattr(offload_env, name), name
        assert name in env_names, name
        assert name not in offload_names, name


def test_env_does_not_import_offload() -> None:
    tree = ast.parse(Path(offload_env.__file__).read_text(encoding="utf-8"))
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
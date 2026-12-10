"""The provider table and settings readers live in offload_config, not offload."""
from __future__ import annotations

import ast
from pathlib import Path

from faraday_ops import offload, offload_config

ROOT = Path(__file__).resolve().parents[1]

MOVED_NAMES = (
    "MODES",
    "HANDOFFS",
    "PROPOSALS",
    "STRATEGIES",
    "PROMPT_TOKEN",
    "BRIEF_TOKEN",
    "INSTRUCTION_TOKEN",
    "KNOWN_TASKS",
    "DEFAULT_DONE_MARKER",
    "DEFAULT_TIMEOUT_S",
    "DEFAULT_MAX_PROMPT_CHARS",
    "DEFAULT_COOLDOWN_S",
    "CANCEL_MODES",
    "OffloadError",
    "_compiles",
    "Provider",
    "_offload_cfg",
    "enabled",
    "_task_list",
    "providers",
    "_policy_cfg",
    "policy_enabled",
    "policy_settings",
    "_log_dir",
    "_parallel_cfg",
    "parallel_enabled",
    "parallel_settings",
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


def test_the_moved_names_live_in_config() -> None:
    config_names = _top_level_names(ROOT / "faraday_ops" / "offload_config.py")
    offload_names = _top_level_names(ROOT / "faraday_ops" / "offload.py")

    for name in MOVED_NAMES:
        assert getattr(offload, name) is getattr(offload_config, name), name
        assert name in config_names, name
        assert name not in offload_names, name


def test_config_does_not_import_offload() -> None:
    tree = ast.parse((ROOT / "faraday_ops" / "offload_config.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "faraday_ops.offload", alias.name
                assert alias.name != "offload", alias.name
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "faraday_ops.offload", node.module
            assert node.module != "offload", node.module
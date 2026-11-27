"""A clean `pip install -r requirements-dev.txt` must be enough to run the suite.

CI failed because numpy was imported at module level by the eye code and its
tests but never declared. This reads the same imports and the same requirement
files, so the next undeclared dependency fails here, with its name.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCAN = ("faraday_ops", "ui", "mcp_servers", "daemons", "tests")
# First-party scripts that tests import by putting the folder on sys.path.
FIRST_PARTY_DIRS = ("tools",)
# import name -> distribution name, where they differ
DISTRIBUTION = {"PIL": "pillow", "yaml": "pyyaml", "Xlib": "python-xlib"}
# Installed by a declared package, so a clean install has them: import -> parent.
TRANSITIVE = {"rich": "textual", "uvicorn": "mcp"}
# Declared by the platform or optional by design, never required on a bare runner.
OPTIONAL = {"AppKit", "Quartz", "objc", "Foundation", "ctypes"}


def _declared() -> set[str]:
    names: set[str] = set()
    for name in ("requirements.txt", "requirements-dev.txt"):
        for line in (ROOT / name).read_text().splitlines():
            line = line.split("#")[0].strip()
            if line and not line.startswith("-"):
                names.add(re.split(r"[=<>~\[ ]", line)[0].lower().replace("_", "-"))
    return names


def _local() -> set[str]:
    found = {p.name for p in ROOT.iterdir() if p.is_dir()} | {p.stem for p in ROOT.glob("*.py")}
    for base in (*SCAN, *FIRST_PARTY_DIRS):
        found |= {p.stem for p in (ROOT / base).glob("*.py")}
    return found


def _toplevel_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in tree.body:  # unconditional, module-level: anything inside try/if/def may be optional
        if isinstance(node, ast.Import):
            modules |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.add(node.module.split(".")[0])
    return modules


def test_every_unconditional_third_party_import_is_declared() -> None:
    declared, local = _declared(), _local()
    missing: dict[str, list[str]] = {}
    for base in SCAN:
        for path in (ROOT / base).rglob("*.py"):
            for module in _toplevel_imports(path):
                if module in sys.stdlib_module_names or module in local or module in OPTIONAL:
                    continue
                dist = DISTRIBUTION.get(module, module).lower().replace("_", "-")
                dist = TRANSITIVE.get(dist, dist)
                if dist not in declared:
                    missing.setdefault(module, []).append(str(path.relative_to(ROOT)))
    assert not missing, f"imported at module level but not in requirements: {missing}"

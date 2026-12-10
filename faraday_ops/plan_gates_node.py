"""Node test gate for JavaScript changes under web/."""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Callable

from .plan_gates import GateResult, _default_runner, _make_base_copy, _remove_tree


def is_js(path: str) -> bool:
    """True for names ending in .js, .mjs or .cjs."""
    return path.endswith((".js", ".mjs", ".cjs"))


def is_node_test(path: str) -> bool:
    """True for names ending in .test.mjs or .test.js."""
    return path.endswith((".test.mjs", ".test.js"))


def node_test_files(root: Path) -> list[str]:
    """Sorted relative paths of every *.test.mjs and *.test.js under root/web, skipping node_modules."""
    web_dir = root / "web"
    if not web_dir.is_dir():
        return []
    
    results: list[str] = []
    for path in web_dir.rglob("*"):
        if path.is_file() and not any("node_modules" in part for part in path.parts):
            name = path.name
            if name.endswith(".test.mjs") or name.endswith(".test.js"):
                rel = path.relative_to(root)
                results.append(str(rel))
    
    return sorted(results)


def failed_node_tests(output: str) -> set[str]:
    """The names from TAP lines matching r"^\\s*not ok \\d+ - (.+?)\\s*$"."""
    pattern = re.compile(r"^\s*not ok \d+ - (.+?)\s*$", re.MULTILINE)
    return set(pattern.findall(output))


def node_gate(
    workspace: Path,
    base: str,
    changed: list[str],
    *,
    run: Callable[[list[str], Path], tuple[int, str]] | None = None,
    node: str = "node",
) -> GateResult:
    """Gate for Node tests: run them in workspace and compare against base."""
    runner = run or _default_runner
    
    # No JavaScript in changed: skip
    js_files = [f for f in changed if is_js(f)]
    if not js_files:
        return GateResult(name="node", ok=True, outcome="skipped", detail="no JavaScript changed")
    
    # Check if node is installed
    if shutil.which(node) is None:
        return GateResult(
            name="node", ok=True, outcome="no-node",
            detail="node is not installed; JavaScript was not checked"
        )
    
    # Find Node test files
    test_files = node_test_files(workspace)
    if not test_files:
        return GateResult(name="node", ok=True, outcome="no-node-tests", detail="no Node test files found")
    
    # Run tests in workspace
    argv = [node, "--no-warnings", "--test", "--test-reporter=tap", *test_files]
    ws_exit, ws_output = runner(argv, workspace)
    
    # Check if output has a "# tests" line
    if not any(line.startswith("# tests") for line in ws_output.splitlines()):
        return GateResult(
            name="node", ok=False, outcome="unknown",
            detail=f"Node test output has no '# tests' line: {ws_output.strip()[-1500:]}"
        )
    
    ws_failures = failed_node_tests(ws_output)
    
    # Make base copy and run tests there
    base_copy = _make_base_copy(workspace, base, overlay_tests=False)
    try:
        base_tree = base_copy / "base"
        # Filter to test files that exist in the base copy
        base_test_files = [f for f in test_files if (base_tree / f).is_file()]
        
        if base_test_files:
            base_argv = [node, "--no-warnings", "--test", "--test-reporter=tap", *base_test_files]
            base_exit, base_output = runner(base_argv, base_tree)
            base_failures = failed_node_tests(base_output)
        else:
            base_failures = set()
    finally:
        _remove_tree(base_copy)
    
    # Find newly failing tests
    new_failures = ws_failures - base_failures
    
    if new_failures:
        failure_list = sorted(new_failures)[:20]
        detail = f"regressions {len(new_failures)}: " + ", ".join(failure_list)
        if len(new_failures) > 20:
            detail += f" (and {len(new_failures) - 20} more)"
        return GateResult(name="node", ok=False, outcome="regressions", detail=detail)
    
    return GateResult(name="node", ok=True, outcome="clean", detail="no new failures")
"""C9: core must import, start and list its tools with an empty plugin registry.

The public repo is Faraday with no plugins installed. These tests prove the
core still works: every module imports, the CLI answers --help, the tool
registry builds, and `faraday plugins` lists every hook bucket.
"""
from __future__ import annotations

import importlib
import json
import pkgutil
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# Modules whose import needs a missing optional system library. Each entry is
# (module_path, reason). The test skips these with the reason recorded here.
SKIP_MODULES: list[tuple[str, str]] = [
    # Add entries here as the import test finds them, with a reason each.
]


def _module_paths() -> list[str]:
    """Walk faraday_ops, mcp_servers and daemons; return dotted module paths."""
    paths: list[str] = []
    for pkg in ("faraday_ops", "mcp_servers", "daemons"):
        pkg_dir = REPO_ROOT / pkg
        if not pkg_dir.is_dir():
            continue
        for mod in pkgutil.walk_packages([str(pkg_dir)], prefix=f"{pkg}."):
            name = mod.name
            if name.endswith(".__main__") or name.endswith(".__main___"):
                continue
            paths.append(name)
    return sorted(paths)


def test_every_core_module_imports():
    """Import every module under faraday_ops, mcp_servers and daemons.

    Skips __main__ modules and modules whose import needs a missing optional
    system library (listed in SKIP_MODULES with a reason each). Fails naming
    any module that raises.
    """
    skip_names = {name for name, _ in SKIP_MODULES}
    failures: list[str] = []
    for name in _module_paths():
        if name in skip_names:
            continue
        try:
            importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001 - the test must name every module that raises
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
    assert not failures, "modules that failed to import:\n" + "\n".join(failures)


def test_cli_help_runs():
    """The faraday CLI entry with ["--help"] exits 0."""
    from faraday_ops import entry

    with pytest.raises(SystemExit) as excinfo:
        entry.main(["--help"])
    assert excinfo.value.code == 0


def test_tool_registry_builds_with_no_plugins():
    """ToolRegistry builds; every spec has a handler and a known kind."""
    from faraday_ops.workbench.tools import ToolRegistry

    registry = ToolRegistry()
    specs = registry.specs()
    assert specs, "ToolRegistry produced no specs"
    known_kinds = {"read", "write", "network", "shell", "delegate"}
    for spec in specs:
        assert spec.handler is not None, f"spec {spec.name!r} has no handler"
        assert spec.kind in known_kinds, (
            f"spec {spec.name!r} has kind {spec.kind!r}, expected one of {known_kinds}"
        )


def test_plugins_command_lists_every_hook():
    """`faraday plugins` output includes every hook bucket."""
    from faraday_ops import cli

    buckets = {
        "tools", "commands", "jobs", "checks", "web_tabs",
        "console_views", "config_sections", "provides", "verifiers",
        "made_kinds", "sandbox_binds", "goal_sources",
    }

    # Capture stdout from cmd_plugins.
    import io
    import contextlib

    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        # Build a minimal args namespace; cmd_plugins ignores args.
        import argparse
        args = argparse.Namespace()
        cli.cmd_plugins({}, args)

    output = sink.getvalue()
    data = json.loads(output)
    for bucket in buckets:
        assert bucket in data, f"`faraday plugins` output is missing bucket {bucket!r}"
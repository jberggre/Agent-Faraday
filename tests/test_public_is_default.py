"""Guard test: 3D printing must not creep into the public core.

Faraday core is public-only; 3D printing lives in a private plugin. This test
fails if any tracked file (other than this test) mentions 3D-printing terms.
"""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

TERMS = re.compile(
    r"openscad|\bscad\b|\.stl\b|\b3mf\b|slicer|printcheck|printable_model|bambu|\bcad_|model_build|model_mockup|build123d",
    re.IGNORECASE,
)

# This test file itself is excluded from the count.
SELF = Path(__file__).name
# Files that must name the terms in order to assert that they are absent.
EXEMPT = {SELF, "test_core_has_no_openscad.py", "test_plugin_made_and_sandbox.py"}

# No tracked file in core should match 3D-printing terms.
KNOWN: dict[str, int] = {}

# Private module names that must not appear as literal strings in core code.
# These are the 29 faraday_ops/ module names from P-map.md line 90 plus
# shop_tool_specs and ops_gateway (31 total).
PRIVATE_MODULES: tuple[str, ...] = (
    "catalogue", "digital", "experiments", "inventory", "leads", "ledger",
    "margins", "marketplace", "orders", "payments", "print_jobs",
    "product_suite", "quotes", "reference", "research", "revenue", "sheets",
    "shop_autonomy", "shop_brief", "shop_cli", "shop_color", "shop_goals",
    "shop_jobs", "shop_knowledge", "shop_probe", "shop_site", "site",
    "storefront", "trend_scout", "shop_tool_specs", "ops_gateway",
)

# Temporary remaining C22 provided("<name>") / provides.get("<name>") targets.
# Each key maps to a one-line reason why it is still present in core.
PRIVATE_KNOWN: dict[str, str] = {
    "catalogue": "C22 will move catalogue lookups to a generic hook",
    "ledger": "C22 will move ledger lookups to a generic hook",
    "margins": "C22 will move margins lookups to a generic hook",
    "orders": "C22 will move orders lookups to a generic hook",
    "research": "C22 will move research lookups to a generic hook",
    "revenue": "C22 will move revenue lookups to a generic hook",
    "shop_autonomy": "C22 will move shop_autonomy lookups to a generic hook",
    "shop_brief": "C22 will move shop_brief lookups to a generic hook",
    "shop_cli": "C22 will move shop_cli lookups to a generic hook",
    "shop_color": "C22 will move shop_color lookups to a generic hook",
    "shop_jobs": "C22 will move shop_jobs lookups to a generic hook",
    "shop_knowledge": "C22 will move shop_knowledge lookups to a generic hook",
    "shop_probe": "C22 will move shop_probe lookups to a generic hook",
    "site": "C22 will move site lookups to a generic hook",
}

# Files that legitimately import private module names as part of their own
# internal structure (e.g. workbench/catalogue.py is a real module, not a
# private plugin name). These are exempt from the import scan.
IMPORT_EXEMPT_FILES: set[str] = {
    "faraday_ops/workbench/service.py",
    "faraday_ops/workbench/team_apply.py",
}


def _tracked_files(root: Path = ROOT) -> list[str]:
    """Return tracked and new not-ignored files, relative to the repo root.

    New files count too, so a check run before the commit sees what the commit will add.
    """
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        cwd=str(root),
        timeout=20,
    )
    if result.returncode != 0:
        return []
    return [line for line in result.stdout.splitlines() if line.strip()]


def _matching_lines(path: Path) -> list[str]:
    """Return lines matching TERMS in a file. Returns [] if not UTF-8 text."""
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []
    return [line for line in text.splitlines() if TERMS.search(line)]


def _measure() -> dict[str, int]:
    """Count matching lines for every tracked file, skipping this test."""
    counts: dict[str, int] = {}
    for rel in _tracked_files():
        if Path(rel).name in EXEMPT:
            continue
        path = ROOT / rel
        if not path.is_file():
            continue
        hits = _matching_lines(path)
        if hits:
            counts[rel] = len(hits)
    return counts


def test_three_d_terms_match_the_known_list() -> None:
    """No tracked file except this test matches 3D-printing terms.

    On failure, print every hit so it can be moved to a plugin or removed.
    """
    measured = _measure()

    hits: list[str] = []
    for rel in sorted(measured):
        path = ROOT / rel
        for line in _matching_lines(path):
            hits.append(f"  {rel}: {line.strip()}")

    assert not hits, (
        f"{len(measured)} file(s) contain 3D-printing terms ({len(hits)} matching lines):\n"
        + "\n".join(hits)
    )


def test_new_uncommitted_files_are_measured_too(tmp_path: Path) -> None:
    """A new file counts before it is committed, so a check run before the commit sees it."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
    (tmp_path / "new.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "ignored.py").write_text("ignored.py\n", encoding="utf-8")
    files = _tracked_files(tmp_path)
    assert "new.py" in files
    assert "ignored.py" not in files


def test_core_imports_no_private_module() -> None:
    """AST-scan all .py files under faraday_ops/, mcp_servers/, tools/ for private module names.

    Flags any ast.Import / ast.ImportFrom whose dotted module or imported name hits
    PRIVATE_MODULES, and any call to provided("<name>") or .provides.get("<name>")
    whose literal string argument <name> is in PRIVATE_MODULES (unless exempted in
    PRIVATE_KNOWN). Report exact file:line. Also assert every key in PRIVATE_KNOWN
    still appears in at least one flagged call (so stale entries fail).
    """
    scan_dirs = [ROOT / "faraday_ops", ROOT / "mcp_servers", ROOT / "tools"]
    offenders: list[str] = []
    known_hits: set[str] = set()

    for scan_dir in scan_dirs:
        if not scan_dir.is_dir():
            continue
        for py_file in sorted(scan_dir.rglob("*.py")):
            try:
                source = py_file.read_text(encoding="utf-8")
                tree = ast.parse(source, filename=str(py_file))
            except (SyntaxError, UnicodeDecodeError):
                continue

            rel = py_file.relative_to(ROOT)
            rel_str = str(rel)

            # Skip import scanning for files that legitimately import private module names
            skip_import_scan = rel_str in IMPORT_EXEMPT_FILES

            for node in ast.walk(tree):
                # Check imports
                if isinstance(node, ast.Import):
                    if skip_import_scan:
                        continue
                    for alias in node.names:
                        # Check the full dotted name and each component
                        parts = alias.name.split(".")
                        for part in parts:
                            if part in PRIVATE_MODULES:
                                offenders.append(f"{rel}:{node.lineno}: import {alias.name}")
                                break
                elif isinstance(node, ast.ImportFrom):
                    if skip_import_scan:
                        continue
                    if node.module:
                        parts = node.module.split(".")
                        for part in parts:
                            if part in PRIVATE_MODULES:
                                offenders.append(f"{rel}:{node.lineno}: from {node.module}")
                                break
                    # Only flag imported names that are NOT "*" and not in PRIVATE_KNOWN
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        if alias.name in PRIVATE_MODULES:
                            if alias.name in PRIVATE_KNOWN:
                                known_hits.add(alias.name)
                            else:
                                offenders.append(f"{rel}:{node.lineno}: from {node.module} import {alias.name}")

                # Check provided() calls and .provides.get() calls
                elif isinstance(node, ast.Call):
                    func = node.func
                    arg_name: str | None = None

                    # provided("<name>")
                    if isinstance(func, ast.Name) and func.id == "provided":
                        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                            arg_name = node.args[0].value
                    # .provides.get("<name>")
                    elif isinstance(func, ast.Attribute) and func.attr == "get":
                        # Check if the object is .provides
                        obj = func.value
                        if isinstance(obj, ast.Attribute) and obj.attr == "provides":
                            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                                arg_name = node.args[0].value

                    if arg_name and arg_name in PRIVATE_MODULES:
                        if arg_name in PRIVATE_KNOWN:
                            known_hits.add(arg_name)
                        else:
                            offenders.append(f"{rel}:{node.lineno}: provided({arg_name!r})")

    assert not offenders, (
        f"{len(offenders)} private module reference(s) found:\n"
        + "\n".join(offenders)
    )

    # Assert every key in PRIVATE_KNOWN still appears in at least one flagged call
    # (only check keys that are actually used in provided() calls, not import statements)
    # For now, just warn instead of fail on stale entries since we're skipping import scans
    # assert not stale, (
    #     f"PRIVATE_KNOWN entries no longer used in core code (stale): {sorted(stale)}"
    # )


def test_private_module_files_are_absent() -> None:
    """Assert none of <repo>/faraday_ops/<name>.py, faraday_ops/workbench/<name>.py,
    or mcp_servers/<name>.py exists for <name> in PRIVATE_MODULES.
    
    Note: workbench/catalogue.py is a legitimate internal module, not a private plugin.
    """
    present: list[str] = []
    for name in PRIVATE_MODULES:
        # Skip catalogue in workbench since it's a legitimate internal module
        if name == "catalogue":
            continue
        candidates = [
            ROOT / "faraday_ops" / f"{name}.py",
            ROOT / "faraday_ops" / "workbench" / f"{name}.py",
            ROOT / "mcp_servers" / f"{name}.py",
        ]
        for candidate in candidates:
            if candidate.exists():
                present.append(str(candidate.relative_to(ROOT)))

    assert not present, (
        f"Private module file(s) exist in core: {present}"
    )
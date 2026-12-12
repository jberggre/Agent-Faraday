"""Gate H6: hollow — refuse placeholder code and tests that cannot fail."""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .plan_gates import GateResult

_PLACEHOLDER_RE = re.compile(r"\bfor now\b|placeholder|in a real implementation|not implemented yet", re.IGNORECASE)


def _git(workspace: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    command = ["git", "-C", str(workspace), *args]
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False)


def _added_lines(workspace: Path, base: str, file: str) -> list[str]:
    """Return the added lines for a file: '+' lines from git diff for tracked files, all lines for untracked."""
    # Check if the file is tracked at base
    show = _git(workspace, ["show", f"{base}:{file}"])
    if show.returncode == 0:
        # Tracked file: get the diff
        diff = _git(workspace, ["diff", base, "--", file])
        if diff.returncode != 0:
            return []
        lines: list[str] = []
        for line in diff.stdout.splitlines():
            if line.startswith("+") and not line.startswith("+++"):
                lines.append(line[1:])
        return lines
    else:
        # Untracked or new file: read all lines
        path = workspace / file
        if not path.is_file():
            return []
        try:
            return path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []


def _is_test_file(path: str) -> bool:
    """True for tests/test_*.py."""
    p = PurePosixPath(path)
    return p.suffix == ".py" and len(p.parts) >= 2 and p.parts[0] == "tests" and p.name.startswith("test_")


def _is_product_file(path: str) -> bool:
    """True for changed .py files not under tests/."""
    p = PurePosixPath(path)
    return p.suffix == ".py" and not (len(p.parts) >= 1 and p.parts[0] == "tests")


def _has_placeholder(lines: list[str]) -> bool:
    """True if any line matches the placeholder pattern."""
    for line in lines:
        if _PLACEHOLDER_RE.search(line):
            return True
    return False


def _is_pass_only_body(body: list[ast.stmt]) -> bool:
    """True if the body is only pass, ..., or a docstring."""
    if not body:
        return True
    # Filter out docstrings
    real: list[ast.stmt] = []
    for stmt in body:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
            continue  # docstring
        real.append(stmt)
    if not real:
        return True
    # All statements must be pass or ...
    for stmt in real:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
            continue
        return False
    return True


def _is_exempt_function(node: ast.FunctionDef | ast.AsyncFunctionDef, parent_class: ast.ClassDef | None) -> bool:
    """True if the function is exempt from the pass-only check."""
    # Check decorators
    for dec in node.decorator_list:
        if isinstance(dec, ast.Name) and dec.id in ("abstractmethod", "overload"):
            return True
        if isinstance(dec, ast.Attribute) and dec.attr in ("abstractmethod", "overload"):
            return True
    # Check if parent class is Protocol or ABC
    if parent_class is not None:
        for base in parent_class.bases:
            if isinstance(base, ast.Name) and base.id in ("Protocol", "ABC"):
                return True
            if isinstance(base, ast.Attribute) and base.attr in ("Protocol", "ABC"):
                return True
    return False


def _find_pass_only_functions(source: str) -> list[str]:
    """Return a list of qualified names for functions/methods whose body is only pass or ..."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    results: list[str] = []

    def visit(body: list[ast.stmt], prefix: str, parent_class: ast.ClassDef | None) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.", node)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if _is_pass_only_body(node.body) and not _is_exempt_function(node, parent_class):
                    results.append(f"{prefix}{node.name}")
                # Recurse into nested functions (rare, but possible)
                visit(node.body, f"{prefix}{node.name}.", parent_class)

    visit(tree.body, "", None)
    return results


def _is_vacuous_assert(node: ast.Assert) -> bool:
    """True if the assert is vacuous: assert True, assert hasattr(...), assert callable(...), assert x is not None alone, or an or-chain of same-name comparisons."""
    test = node.test
    # assert True
    if isinstance(test, ast.Constant) and test.value is True:
        return True
    # assert hasattr(...) or assert callable(...)
    if isinstance(test, ast.Call):
        func = test.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
        if name in ("hasattr", "callable"):
            return True
    # assert x is not None alone (not in an or-chain)
    if isinstance(test, ast.Compare):
        if len(test.ops) == 1 and isinstance(test.ops[0], ast.IsNot):
            # Check if the left side is a Name and the right is None
            if isinstance(test.left, ast.Name) and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value is None:
                return True
    # or-chain where every operand compares the same name with is None, is True, or is False
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
        names: set[str] = set()
        all_vacuous = True
        for value in test.values:
            if not isinstance(value, ast.Compare):
                all_vacuous = False
                break
            if len(value.ops) != 1:
                all_vacuous = False
                break
            op = value.ops[0]
            if not isinstance(op, (ast.Is, ast.IsNot)):
                all_vacuous = False
                break
            if not isinstance(value.left, ast.Name):
                all_vacuous = False
                break
            names.add(value.left.id)
            # The right side must be None, True, or False
            if not isinstance(value.comparators[0], ast.Constant):
                all_vacuous = False
                break
            if value.comparators[0].value not in (None, True, False):
                all_vacuous = False
                break
        if all_vacuous and len(names) == 1:
            return True
    return False


def _has_real_assert(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True if the function has at least one non-vacuous assert or a pytest.raises block."""
    has_raises = False
    for child in ast.walk(node):
        if isinstance(child, ast.Assert):
            if not _is_vacuous_assert(child):
                return True
        elif isinstance(child, ast.Call):
            func = child.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if name == "raises":
                has_raises = True
    return has_raises


def _find_vacuous_tests(source: str) -> list[str]:
    """Return a list of qualified names for test functions whose asserts are all vacuous or that have no assert."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    results: list[str] = []

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                if not _has_real_assert(node):
                    results.append(f"{prefix}{node.name}")

    visit(tree.body, "")
    return results


def hollow_gate(workspace: Path, base: str, changed: list[str]) -> "GateResult":
    """Gate H6: refuse placeholder code and tests that cannot fail."""
    from .plan_gates import GateResult

    py_files = [f for f in changed if f.endswith(".py")]
    if not py_files:
        return GateResult(name="hollow", ok=True, outcome="not-applicable", detail="no .py file changed")

    problems: list[str] = []

    for file in py_files:
        lines = _added_lines(workspace, base, file)
        if not lines:
            continue

        if _is_product_file(file):
            # Check for placeholder text
            if _has_placeholder(lines):
                problems.append(f"{file}: placeholder text in added lines")
            # Check for pass-only functions
            source = "\n".join(lines)
            pass_only = _find_pass_only_functions(source)
            if pass_only:
                problems.append(f"{file}: pass-only function(s): {', '.join(pass_only[:5])}")

        elif _is_test_file(file):
            # Check for vacuous tests
            source = "\n".join(lines)
            vacuous = _find_vacuous_tests(source)
            if vacuous:
                problems.append(f"{file}: vacuous test(s): {', '.join(vacuous[:5])}")

    if problems:
        detail = "; ".join(problems[:10])
        return GateResult(name="hollow", ok=False, outcome="hollow", detail=detail)

    return GateResult(name="hollow", ok=True, outcome="clean", detail="no hollow code found")

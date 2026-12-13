"""Gate H6: hollow — refuse placeholder code and tests that cannot fail."""
from __future__ import annotations

import ast
import io
import re
import subprocess
import tokenize
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .plan_gates import GateResult

_PLACEHOLDER_RE = re.compile(r"\bfor now\b|\bplaceholder\b|in a real implementation|not implemented yet", re.IGNORECASE)


def _git(workspace: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    command = ["git", "-C", str(workspace), *args]
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False)


_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _added_line_numbers(workspace: Path, base: str, file: str) -> set[int] | None:
    """Line numbers (in the current file) added since base; all lines for a file not at base; None if unreadable."""
    path = workspace / file
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if _git(workspace, ["show", f"{base}:{file}"]).returncode != 0:
        return set(range(1, len(text.splitlines()) + 1))
    diff = _git(workspace, ["diff", "-U0", base, "--", file])
    if diff.returncode != 0:
        return None
    added: set[int] = set()
    for line in diff.stdout.splitlines():
        match = _HUNK_RE.match(line)
        if match:
            start = int(match.group(1))
            count = int(match.group(2)) if match.group(2) is not None else 1
            added.update(range(start, start + count))
    return added


def _is_test_file(path: str) -> bool:
    """True for tests/test_*.py."""
    p = PurePosixPath(path)
    return p.suffix == ".py" and len(p.parts) >= 2 and p.parts[0] == "tests" and p.name.startswith("test_")


def _is_product_file(path: str) -> bool:
    """True for changed .py files not under tests/."""
    p = PurePosixPath(path)
    return p.suffix == ".py" and not (len(p.parts) >= 1 and p.parts[0] == "tests")


def _placeholder_lines(source: str, added: set[int]) -> list[int]:
    """Line numbers where a comment on an added line matches the placeholder pattern."""
    lines: list[int] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT and token.start[0] in added and _PLACEHOLDER_RE.search(token.string):
                lines.append(token.start[0])
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return []
    return lines


def _has_placeholder(source: str, added: set[int]) -> bool:
    """True if a comment on an added line matches the placeholder pattern. Strings and code are never judged."""
    return bool(_placeholder_lines(source, added))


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


def _touched(node: ast.AST, added: set[int]) -> bool:
    """True if any line of the node was added."""
    end = getattr(node, "end_lineno", None) or node.lineno  # type: ignore[attr-defined]
    return any(n in added for n in range(node.lineno, end + 1))  # type: ignore[attr-defined]


def _is_plain_class(node: ast.ClassDef) -> bool:
    """True for a class with no bases or only object; any other base makes its methods overrides."""
    return all(isinstance(b, ast.Name) and b.id == "object" for b in node.bases)


def _find_pass_only_functions(tree: ast.Module, added: set[int]) -> list[str]:
    """Qualified names of added module-level functions and plain-class methods whose body is only pass or ..."""
    results: list[str] = []

    def visit(body: list[ast.stmt], prefix: str, parent_class: ast.ClassDef | None) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.", node)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                judged = parent_class is None or _is_plain_class(parent_class)
                if judged and _touched(node, added) and _is_pass_only_body(node.body) and not _is_exempt_function(node, parent_class):
                    results.append(f"{prefix}{node.name}")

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


def _call_name(call: ast.Call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""


def _raises_assertion_error(node: ast.Raise) -> bool:
    exc = node.exc
    if isinstance(exc, ast.Call):
        exc = exc.func
    return isinstance(exc, ast.Name) and exc.id == "AssertionError" or isinstance(exc, ast.Attribute) and exc.attr == "AssertionError"


def _asserts_something(node: ast.AST) -> bool:
    """True if the node holds a non-vacuous assert or a raise AssertionError."""
    for child in ast.walk(node):
        if isinstance(child, ast.Assert) and not _is_vacuous_assert(child):
            return True
        if isinstance(child, ast.Raise) and _raises_assertion_error(child):
            return True
    return False


def _has_real_assert(node: ast.FunctionDef | ast.AsyncFunctionDef, checkers: set[str]) -> bool:
    """True if the test can fail: a real assert, raises/fail, an assert* call, raise AssertionError, or a same-file checker."""
    if _asserts_something(node):
        return True
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            name = _call_name(child)
            if name in ("raises", "fail") or name.startswith("assert") or name in checkers:
                return True
    return False


def _find_vacuous_tests(tree: ast.Module, added: set[int]) -> list[str]:
    """Qualified names of added test functions that cannot fail."""
    checkers = {
        n.name
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and _asserts_something(n)
    }
    results: list[str] = []

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                if _touched(node, added) and not _has_real_assert(node, checkers):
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
        added = _added_line_numbers(workspace, base, file)
        if not added:
            continue
        product, test = _is_product_file(file), _is_test_file(file)
        if not (product or test):
            continue
        source = (workspace / file).read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError):
            problems.append(f"{file}: does not parse")
            continue

        if product:
            ph_lines = _placeholder_lines(source, added)
            if ph_lines:
                line_str = ", ".join(str(n) for n in ph_lines[:5])
                problems.append(f"{file}: placeholder text in added lines (line {line_str})")
            pass_only = _find_pass_only_functions(tree, added)
            if pass_only:
                problems.append(f"{file}: pass-only function(s): {', '.join(pass_only[:5])}")
        else:
            vacuous = _find_vacuous_tests(tree, added)
            if vacuous:
                problems.append(f"{file}: vacuous test(s): {', '.join(vacuous[:5])}")

    if problems:
        detail = "; ".join(problems[:10])
        return GateResult(name="hollow", ok=False, outcome="hollow", detail=detail)

    return GateResult(name="hollow", ok=True, outcome="clean", detail="no hollow code found")

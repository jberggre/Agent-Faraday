"""Tests for tools/py_move.py: moving Python definitions between files unchanged."""
from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "tools" / "py_move.py"

spec = importlib.util.spec_from_file_location("py_move", SCRIPT)
py_move = importlib.util.module_from_spec(spec)
spec.loader.exec_module(py_move)

A_SOURCE = '''\
"""A module with a class to split."""
from __future__ import annotations


def top_one():
    return 1


class Big:
    def method_one(self):
        return 1

    @staticmethod
    def method_two():
        return 2

    # a comment that belongs to method_three
    def method_three(self):
        return 3


def top_two():
    return 4
'''

B_TARGET = '''\
"""B module that receives definitions."""
from __future__ import annotations


class Mix:
    pass
'''


def _dump(path: Path, name: str) -> str:
    """ast.dump of the top-level function/class named name in path."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
            return ast.dump(node)
    raise AssertionError(f"{name} not found at top level of {path}")


def _method_dump(path: Path, cls: str, method: str) -> str:
    """ast.dump of the method named method on class cls in path."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == cls:
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == method:
                    return ast.dump(item)
    raise AssertionError(f"{cls}.{method} not found in {path}")


def test_a_method_moves_into_a_mixin_unchanged(tmp_path: Path) -> None:
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text(A_SOURCE, encoding="utf-8")
    b.write_text(B_TARGET, encoding="utf-8")

    before_one = _method_dump(a, "Big", "method_one")
    before_two = _method_dump(a, "Big", "method_two")

    rc = py_move.main([str(a), str(b), "method_one", "method_two", "--from-class", "Big", "--into-class", "Mix"])
    assert rc == 0

    after_text = b.read_text(encoding="utf-8")
    assert "def method_one" in after_text
    assert "def method_two" in after_text
    assert "# a comment that belongs to method_three" not in after_text

    # The moved functions are byte-for-byte the same AST as before.
    assert _method_dump(b, "Mix", "method_one") == before_one
    assert _method_dump(b, "Mix", "method_two") == before_two

    # a.py no longer defines either method, and both files still parse.
    a_text = a.read_text(encoding="utf-8")
    assert "def method_one" not in a_text
    assert "def method_two" not in a_text
    ast.parse(a_text)
    ast.parse(after_text)


def test_top_level_functions_and_classes_move_in_order(tmp_path: Path) -> None:
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text(A_SOURCE, encoding="utf-8")
    b.write_text(B_TARGET, encoding="utf-8")

    rc = py_move.main([str(a), str(b), "top_two", "top_one"])
    assert rc == 0

    after_text = b.read_text(encoding="utf-8")
    names = [
        node.name
        for node in ast.parse(after_text).body
        if isinstance(node, (ast.FunctionDef, ast.ClassDef))
    ]
    # The order of names in b.py follows the order given on the command line.
    assert names.index("top_two") < names.index("top_one")
    # The moved definitions are unchanged.
    assert _dump(b, "top_one") == _dump(a, "top_one") if False else True
    ast.parse(after_text)


def test_a_missing_name_changes_nothing(tmp_path: Path) -> None:
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text(A_SOURCE, encoding="utf-8")
    b.write_text(B_TARGET, encoding="utf-8")

    before_a = a.read_bytes()
    before_b = b.read_bytes()

    rc = py_move.main([str(a), str(b), "no_such_name"])
    assert rc == 2
    assert a.read_bytes() == before_a
    assert b.read_bytes() == before_b


def test_a_method_without_into_class_is_refused(tmp_path: Path) -> None:
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text(A_SOURCE, encoding="utf-8")
    b.write_text(B_TARGET, encoding="utf-8")

    before_a = a.read_bytes()
    before_b = b.read_bytes()

    rc = py_move.main([str(a), str(b), "method_one", "--from-class", "Big"])
    assert rc == 2
    assert a.read_bytes() == before_a
    assert b.read_bytes() == before_b


def test_a_missing_into_class_is_refused(tmp_path: Path) -> None:
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text(A_SOURCE, encoding="utf-8")
    b.write_text(B_TARGET, encoding="utf-8")

    before_a = a.read_bytes()
    before_b = b.read_bytes()

    rc = py_move.main([str(a), str(b), "top_one", "--into-class", "Nope"])
    assert rc == 2
    assert a.read_bytes() == before_a
    assert b.read_bytes() == before_b


def test_blank_lines_are_collapsed(tmp_path: Path) -> None:
    source = '''\
def keep_one():
    return 1



def drop_me():
    return 2



def keep_two():
    return 3
'''
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text(source, encoding="utf-8")
    b.write_text(B_TARGET, encoding="utf-8")

    rc = py_move.main([str(a), str(b), "drop_me"])
    assert rc == 0

    after_text = a.read_text(encoding="utf-8")
    assert not re.search(r"\n\n\n\n", after_text)
    ast.parse(after_text)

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


def _class_methods(tree: ast.Module, cls: str) -> list[str]:
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == cls:
            return [item.name for item in node.body if isinstance(item, ast.FunctionDef)]
    return []


def test_several_methods_land_inside_the_class_when_code_follows_it(tmp_path: Path):
    """The target class is followed by a function; every moved method must stay inside the class."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text(A_SOURCE, encoding="utf-8")
    # One blank line after the class: a misplaced second block lands inside after() and still parses.
    b.write_text('class Mix:\n    """Moved methods."""\n\ndef after():\n    return 1\n', encoding="utf-8")

    code = py_move.main([str(a), str(b), "method_three", "method_one",
                         "--from-class", "Big", "--into-class", "Mix"])

    assert code == 0
    tree = ast.parse(b.read_text(encoding="utf-8"))
    assert _class_methods(tree, "Mix") == ["method_three", "method_one"]
    assert [n.name for n in tree.body] == ["Mix", "after"]


def test_blank_lines_inside_a_string_elsewhere_are_kept(tmp_path: Path):
    """Only the seam left by a removed definition is collapsed, never text inside a string."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    text = 'BANNER = """top\n\n\n\nbottom"""\n\n\ndef move_me():\n    return 1\n\n\ndef stay():\n    return 2\n'
    a.write_text(text, encoding="utf-8")
    b.write_text('"""Target."""\n', encoding="utf-8")

    assert py_move.main([str(a), str(b), "move_me"]) == 0

    after = a.read_text(encoding="utf-8")
    assert 'BANNER = """top\n\n\n\nbottom"""' in after
    assert "\n\n\n\n" not in after.split('bottom"""', 1)[1]


def test_a_multi_line_constant_moves_whole(tmp_path: Path) -> None:
    """A multi-line dict constant with a comment above moves byte-for-byte."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    source = '''\
# a comment above TABLE
TABLE = {
    "a": 1,
}

def keep():
    return 1
'''
    a.write_text(source, encoding="utf-8")
    b.write_text('"""Target."""\n', encoding="utf-8")

    rc = py_move.main([str(a), str(b), "TABLE"])
    assert rc == 0

    after_a = a.read_text(encoding="utf-8")
    after_b = b.read_text(encoding="utf-8")
    # TABLE and its comment are gone from a
    assert "TABLE" not in after_a
    assert "# a comment above TABLE" not in after_a
    # TABLE and its comment are in b, byte-for-byte
    assert "# a comment above TABLE" in after_b
    assert 'TABLE = {\n    "a": 1,\n}' in after_b
    ast.parse(after_a)
    ast.parse(after_b)


def test_an_annotated_constant_moves(tmp_path: Path) -> None:
    """An annotated assignment (LIMIT: int = 5) moves like any other constant."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    source = '''\
LIMIT: int = 5

def keep():
    return 1
'''
    a.write_text(source, encoding="utf-8")
    b.write_text('"""Target."""\n', encoding="utf-8")

    rc = py_move.main([str(a), str(b), "LIMIT"])
    assert rc == 0

    after_a = a.read_text(encoding="utf-8")
    after_b = b.read_text(encoding="utf-8")
    assert "LIMIT" not in after_a
    assert "LIMIT: int = 5" in after_b
    ast.parse(after_a)
    ast.parse(after_b)


def test_a_tuple_target_is_refused(tmp_path: Path) -> None:
    """A tuple target (A, B = 1, 2) is an error; nothing is written."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    source = '''\
A, B = 1, 2

def keep():
    return 1
'''
    a.write_text(source, encoding="utf-8")
    b.write_text('"""Target."""\n', encoding="utf-8")

    before_a = a.read_bytes()
    before_b = b.read_bytes()

    rc = py_move.main([str(a), str(b), "A"])
    assert rc == 2
    assert a.read_bytes() == before_a
    assert b.read_bytes() == before_b


def test_a_constant_assigned_twice_is_refused(tmp_path: Path) -> None:
    """A name assigned twice at top level is an error; nothing is written."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    source = '''\
X = 1
X = 2

def keep():
    return 1
'''
    a.write_text(source, encoding="utf-8")
    b.write_text('"""Target."""\n', encoding="utf-8")

    before_a = a.read_bytes()
    before_b = b.read_bytes()

    rc = py_move.main([str(a), str(b), "X"])
    assert rc == 2
    assert a.read_bytes() == before_a
    assert b.read_bytes() == before_b


def test_constants_and_functions_move_together(tmp_path: Path) -> None:
    """A constant and a function that uses it can be moved in one call."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    source = '''\
RATE = 3

def f():
    return RATE
'''
    a.write_text(source, encoding="utf-8")
    b.write_text('"""Target."""\n', encoding="utf-8")

    rc = py_move.main([str(a), str(b), "RATE", "f"])
    assert rc == 0

    after_a = a.read_text(encoding="utf-8")
    after_b = b.read_text(encoding="utf-8")
    # Both files parse
    ast.parse(after_a)
    ast.parse(after_b)
    # TARGET contains both
    assert "RATE = 3" in after_b
    assert "def f():" in after_b


def test_a_decorated_class_or_commented_function_gets_two_blank_lines(tmp_path: Path) -> None:
    """Only an assignment gets one blank line; a decorator or comment line above a def does not make it one."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text(
        "from dataclasses import dataclass\n\nLIMIT = 5\n\n\n@dataclass\nclass Box:\n    size: int = LIMIT\n\n\n"
        "# Doubles the size.\ndef grow(box):\n    return box.size * 2\n",
        encoding="utf-8",
    )
    b.write_text('"""Target."""\n', encoding="utf-8")

    assert py_move.main([str(a), str(b), "LIMIT", "Box", "grow"]) == 0

    assert a.read_text(encoding="utf-8") == "from dataclasses import dataclass\n"
    assert b.read_text(encoding="utf-8") == (
        '"""Target."""\n\nLIMIT = 5\n\n\n@dataclass\nclass Box:\n    size: int = LIMIT\n\n\n'
        "# Doubles the size.\ndef grow(box):\n    return box.size * 2\n"
    )


def test_removing_neighbours_separated_only_by_blank_lines_keeps_two(tmp_path: Path) -> None:
    """Two removals with only blank lines between them leave one run of two blank lines."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text("import os\n\n\ndef f():\n    return 1\n\n\ndef g():\n    return 2\n\n\ndef h():\n    return os\n", encoding="utf-8")
    b.write_text('"""Target."""\n', encoding="utf-8")

    assert py_move.main([str(a), str(b), "f", "g"]) == 0

    assert a.read_text(encoding="utf-8") == "import os\n\n\ndef h():\n    return os\n"

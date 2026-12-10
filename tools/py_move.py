#!/usr/bin/env python3
"""Move Python definitions between files unchanged.

    python tools/py_move.py SOURCE TARGET NAME [NAME ...] [--from-class CLS] [--into-class CLS]

Each NAME is a top-level function or class in SOURCE, or with --from-class, a
method of class CLS in SOURCE. A definition's lines run from its first decorator
(or its def/class line) to its end_lineno; comment lines directly above it, at
the same indentation with no blank line between, move with it. The lines are
removed from SOURCE (collapsing any run of three or more blank lines this leaves
to two) and appended to TARGET: with --into-class at the end of that class's
body, each block preceded by one blank line; otherwise at the end of TARGET,
each block preceded by two blank lines. Imports are not touched.

Exit code is 0 on success, 2 when a name is missing or duplicated, a target or
--into-class does not exist, or either file would not parse after the change.
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path


def _find_top_level(tree: ast.Module, name: str) -> ast.FunctionDef | ast.ClassDef | ast.Assign | ast.AnnAssign | None:
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
            return node
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == name:
            return node
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
            return node
    return None


def _find_method(tree: ast.Module, cls: str, method: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == cls:
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == method:
                    return item
    return None


def _find_class(tree: ast.Module, cls: str) -> ast.ClassDef | None:
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == cls:
            return node
    return None


def _collect_comment_lines(lines: list[str], start: int, indent: str) -> list[int]:
    """Return indices of comment lines directly above line start (0-based), same indent, no blank between."""
    result: list[int] = []
    i = start - 1
    while i >= 0:
        raw = lines[i]
        stripped = raw.lstrip()
        if not stripped:
            break
        if not stripped.startswith("#"):
            break
        # Check indentation: must be same as the definition's indentation
        raw_indent = raw[: len(raw) - len(stripped)]
        if raw_indent != indent:
            break
        result.append(i)
        i -= 1
    result.reverse()
    return result


def _definition_lines(lines: list[str], node: ast.FunctionDef | ast.ClassDef | ast.Assign | ast.AnnAssign) -> tuple[int, int]:
    """Return (start, end) 0-based inclusive line indices for a definition including decorators."""
    start = node.lineno - 1
    if hasattr(node, "decorator_list") and node.decorator_list:
        first_dec = node.decorator_list[0]
        start = first_dec.lineno - 1
    end = node.end_lineno - 1
    return start, end


def _remove_lines(lines: list[str], removed: set[int]) -> list[str]:
    """Drop the removed lines; where a removal leaves three or more blank lines, keep two.

    Only the seams left by a removal are collapsed, so blank lines inside a string elsewhere stay.
    """
    out: list[str] = []
    seams: list[int] = []
    for index, line in enumerate(lines):
        if index in removed:
            if not seams or seams[-1] != len(out):
                seams.append(len(out))
            continue
        out.append(line)
    for seam in reversed(seams):
        # A later collapse can already have removed the lines this seam pointed past.
        low = min(seam, len(out))
        while low > 0 and not out[low - 1].strip():
            low -= 1
        high = min(seam, len(out))
        while high < len(out) and not out[high].strip():
            high += 1
        if high == len(out):
            # A removal that reached the end of the file leaves no blank lines after the last code.
            del out[low:]
        elif high - low > 2:
            del out[low + 2:high]
    return out


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Move Python definitions between files.")
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("names", nargs="+")
    parser.add_argument("--from-class", default=None)
    parser.add_argument("--into-class", default=None)
    args = parser.parse_args(argv)

    source_path: Path = args.source
    target_path: Path = args.target
    names: list[str] = args.names
    from_class: str | None = args.from_class
    into_class: str | None = args.into_class

    if not source_path.exists():
        print(f"py_move: source not found: {source_path}", file=sys.stderr)
        return 2
    if not target_path.exists():
        print(f"py_move: target not found: {target_path}", file=sys.stderr)
        return 2

    source_text = source_path.read_text(encoding="utf-8")
    target_text = target_path.read_text(encoding="utf-8")

    try:
        source_tree = ast.parse(source_text)
        target_tree = ast.parse(target_text)
    except SyntaxError as exc:
        print(f"py_move: parse error: {exc}", file=sys.stderr)
        return 2

    source_lines = source_text.splitlines(keepends=True)
    target_lines = target_text.splitlines(keepends=True)

    # Validate --into-class exists in target
    if into_class is not None:
        if _find_class(target_tree, into_class) is None:
            print(f"py_move: --into-class {into_class!r} not found in {target_path}", file=sys.stderr)
            return 2

    # Collect blocks to move
    blocks: list[str] = []
    assignments: set[int] = set()  # indices into blocks of moved assignments, which get one blank line
    removed_indices: set[int] = set()
    moved_names: list[str] = []

    for name in names:
        if from_class is not None:
            # Looking for a method
            node = _find_method(source_tree, from_class, name)
            if node is None:
                print(f"py_move: method {name!r} not found in class {from_class!r} of {source_path}", file=sys.stderr)
                return 2
            # Check for duplicates
            count = sum(
                1
                for item in next(
                    n for n in source_tree.body if isinstance(n, ast.ClassDef) and n.name == from_class
                ).body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == name
            )
            if count > 1:
                print(f"py_move: method {name!r} found {count} times in class {from_class!r}", file=sys.stderr)
                return 2
            # Check --into-class is required
            if into_class is None:
                print("py_move: moving a method requires --into-class", file=sys.stderr)
                return 2
            # Check indentation matches target class body (4 spaces)
            method_indent = "    "
            target_cls_node = _find_class(target_tree, into_class)
            if target_cls_node is None:
                print(f"py_move: --into-class {into_class!r} not found in {target_path}", file=sys.stderr)
                return 2
            # The method's indentation must equal the target class body's indentation
            # We assume 4 spaces for both; if the method uses different indentation, refuse
            start, end = _definition_lines(source_lines, node)
            actual_indent = source_lines[start][: len(source_lines[start]) - len(source_lines[start].lstrip())]
            if actual_indent != method_indent:
                print(f"py_move: method {name!r} indentation ({actual_indent!r}) does not match target class body (4 spaces)", file=sys.stderr)
                return 2
            # Collect comment lines above
            comment_indices = _collect_comment_lines(source_lines, start, method_indent)
            block_start = comment_indices[0] if comment_indices else start
            block_end = end
            block_lines = source_lines[block_start : block_end + 1]
            blocks.append("".join(block_lines))
            for i in range(block_start, block_end + 1):
                removed_indices.add(i)
            moved_names.append(name)
        else:
            # Looking for a top-level definition
            node = _find_top_level(source_tree, name)
            if node is None:
                print(f"py_move: top-level name {name!r} not found in {source_path}", file=sys.stderr)
                return 2
            # Check for duplicates
            count = sum(
                1
                for n in source_tree.body
                if (
                    (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name)
                    or (isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) and n.targets[0].id == name)
                    or (isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.target.id == name)
                )
            )
            if count > 1:
                print(f"py_move: top-level name {name!r} found {count} times in {source_path}", file=sys.stderr)
                return 2
            # Check for tuple targets
            if isinstance(node, ast.Assign) and len(node.targets) > 1:
                print(f"py_move: assignment {name!r} has multiple targets", file=sys.stderr)
                return 2
            # Check --into-class is not used
            if into_class is not None:
                print("py_move: moving a top-level definition with --into-class is not allowed", file=sys.stderr)
                return 2
            start, end = _definition_lines(source_lines, node)
            comment_indices = _collect_comment_lines(source_lines, start, "")
            block_start = comment_indices[0] if comment_indices else start
            block_end = end
            block_lines = source_lines[block_start : block_end + 1]
            blocks.append("".join(block_lines))
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                assignments.add(len(blocks) - 1)
            for i in range(block_start, block_end + 1):
                removed_indices.add(i)
            moved_names.append(name)

    # Remove moved lines from source, then collapse blank runs only at the seams the removals left
    new_source_text = "".join(_remove_lines(source_lines, removed_indices))

    # Append blocks to target
    if into_class is not None:
        # Append at end of class body, each block preceded by one blank line
        target_cls_node = _find_class(target_tree, into_class)
        if target_cls_node is None:
            print(f"py_move: --into-class {into_class!r} not found in {target_path}", file=sys.stderr)
            return 2
        # Find the last line of the class body
        last_end = target_cls_node.end_lineno  # 1-based, so this is the line after the last body line
        # Insert blocks before the last line (which is the end of the class)
        # Actually, we need to insert after the last body line but before any trailing content
        # For simplicity, append to the end of the file and then re-parse
        # But the spec says "at the end of that class's body"
        # We'll insert after the last line of the class body
        insert_at = last_end  # 0-based index of the line after the class body
        for block in blocks:
            new_target_lines = target_lines[:insert_at] + ["\n"] + [block] + target_lines[insert_at:]
            target_lines = new_target_lines
            insert_at += 2  # the blank line and the block, each one element of target_lines
        new_target_text = "".join(target_lines)
    else:
        # Append at end of file, each block preceded by two blank lines for functions/classes, one for assignments
        for index, block in enumerate(blocks):
            target_lines.append("\n" if index in assignments else "\n\n")
            target_lines.append(block)
        new_target_text = "".join(target_lines)

    # Validate both files parse
    try:
        ast.parse(new_source_text)
        ast.parse(new_target_text)
    except SyntaxError as exc:
        print(f"py_move: parse error after change: {exc}", file=sys.stderr)
        return 2

    # Write both files
    source_path.write_text(new_source_text, encoding="utf-8")
    target_path.write_text(new_target_text, encoding="utf-8")

    total_lines = sum(len(b.splitlines()) for b in blocks)
    print(f"moved {len(blocks)} definitions ({total_lines} lines) from {source_path} to {target_path}: {', '.join(moved_names)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

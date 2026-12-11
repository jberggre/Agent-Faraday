"""Tests for the offload_report split."""
import ast
from pathlib import Path

import faraday_ops.offload as offload
import faraday_ops.offload_report as offload_report


def test_the_moved_names_live_in_report():
    names = [
        "PROBE_TIMEOUT_S",
        "_normalise_reply",
        "compare_replies",
        "_probe",
        "_allowance",
        "_uncapped_names",
        "usage",
        "_watch_data_dir",
        "_start_watch",
        "_finish_watch",
        "_watch_sink",
        "_CONNECTOR_TARGETS",
        "_share_connectors",
    ]
    report_path = Path(offload_report.__file__)
    offload_path = Path(offload.__file__)

    report_tree = ast.parse(report_path.read_text(encoding="utf-8"))
    offload_tree = ast.parse(offload_path.read_text(encoding="utf-8"))

    report_defs = set()
    for node in report_tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            report_defs.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    report_defs.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            report_defs.add(node.target.id)

    offload_defs = set()
    for node in offload_tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            offload_defs.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    offload_defs.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            offload_defs.add(node.target.id)

    for name in names:
        assert getattr(offload, name) is getattr(offload_report, name), f"{name} mismatch"
        assert name in report_defs, f"{name} not defined in offload_report.py"
        assert name not in offload_defs, f"{name} still defined in offload.py"


def test_report_does_not_import_offload():
    report_path = Path(offload_report.__file__)
    tree = ast.parse(report_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "faraday_ops.offload", "offload_report imports faraday_ops.offload"
        elif isinstance(node, ast.ImportFrom):
            if node.module == "faraday_ops.offload":
                raise AssertionError("offload_report imports faraday_ops.offload")
            if node.module is None and node.level == 1:
                for alias in node.names:
                    assert alias.name != "offload", "offload_report imports offload from faraday_ops"


def test_offload_py_is_at_most_1900_lines():
    offload_path = Path(offload.__file__)
    lines = offload_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 1900, f"offload.py has {len(lines)} lines, expected <= 1900"
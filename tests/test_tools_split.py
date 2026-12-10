"""Tests for the split of git tools into tools_git.py."""

from pathlib import Path

from faraday_ops.workbench import tools, tools_git


def test_tools_py_is_shorter_after_the_git_move() -> None:
    """faraday_ops/workbench/tools.py has at most 2,230 lines."""
    tools_path = Path(__file__).parent.parent / "faraday_ops" / "workbench" / "tools.py"
    line_count = len(tools_path.read_text(encoding="utf-8").splitlines())
    assert line_count <= 2230, f"tools.py has {line_count} lines, expected at most 2230"


def test_the_git_tools_live_in_tools_git() -> None:
    """For each moved name, getattr(tools, name) is getattr(tools_git, name)."""
    moved_names = [
        "_git_call",
        "_git",
        "_git_status",
        "_git_diff",
        "_git_commit_paths",
        "_git_identity",
        "_git_commit",
        "_git_log",
        "GIT_SAFE",
        "_ATTRIBUTION",
        "_COMMIT_OPTIONS",
    ]
    for name in moved_names:
        assert getattr(tools, name) is getattr(tools_git, name), f"{name} not re-exported correctly"
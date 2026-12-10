"""K9: the project and team methods live in service_projects, not service.py."""

from __future__ import annotations

from pathlib import Path

from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.service_projects import _ProjectsMixin

MOVED_METHODS = [
    "project_trust",
    "project_files",
    "_project_path",
    "_project_name",
    "team_tree",
    "team_advice",
    "team_preview",
    "team_apply",
    "_team_service",
    "project_git_status",
    "project_git_commit_push",
    "project_branch_panel",
    "project_scripts",
]


def test_service_py_is_at_most_1830_lines():
    service_py = Path(__file__).resolve().parents[1] / "faraday_ops" / "workbench" / "service.py"
    assert len(service_py.read_text().splitlines()) <= 1830


def test_the_project_methods_live_in_the_mixin():
    for name in MOVED_METHODS:
        assert name not in WorkbenchService.__dict__, f"{name} is still defined on WorkbenchService"
        assert getattr(WorkbenchService, name) is getattr(_ProjectsMixin, name), (
            f"{name} does not resolve to the _ProjectsMixin method"
        )
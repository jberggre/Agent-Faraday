"""A project made with New project still opens after Faraday restarts."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops.workbench.workspaces import WorkspaceError, WorkspaceService


def service(tmp_path: Path, home: Path) -> WorkspaceService:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    cfg = {"offload": {"cwd_roots": ["."]}, "workbench": {"projects_home": str(home)}}
    return WorkspaceService(cfg, repo_root=repo, install_root=repo, home=tmp_path)


def test_a_created_project_opens_in_the_next_process(tmp_path):
    home = tmp_path / "Faraday Projects"
    first = service(tmp_path, home)
    made = first.ensure_projects_home() / "site"
    made.mkdir()
    assert first.resolve(str(made)) == made
    assert service(tmp_path, home).resolve(str(made)) == made


def test_new_projects_still_go_to_the_projects_folder_after_a_restart(tmp_path):
    home = tmp_path / "Faraday Projects"
    service(tmp_path, home).ensure_projects_home()
    assert service(tmp_path, home).roots[0] == home


def test_starting_does_not_create_the_folder(tmp_path):
    home = tmp_path / "Faraday Projects"
    service(tmp_path, home)
    assert not home.exists()


def test_a_link_in_its_place_is_not_allowed(tmp_path):
    outside = tmp_path / "outside"
    (outside / "x").mkdir(parents=True)
    home = tmp_path / "Faraday Projects"
    home.symlink_to(outside)
    with pytest.raises(WorkspaceError):
        service(tmp_path, home).resolve(str(outside / "x"))

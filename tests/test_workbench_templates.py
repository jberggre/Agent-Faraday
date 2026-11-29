"""Starter templates for new projects: fixed files, names escaped per file type, nothing else written."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from faraday_ops.workbench import discover, preview
from faraday_ops.workbench.errors import WorkbenchError


def test_a_website_template_seeds_a_page_the_preview_can_show(tmp_path: Path) -> None:
    made = discover.create_project(tmp_path, "My bakery", "website")
    project = Path(made["path"])
    assert made["template"] == "website"
    assert {p.name for p in project.iterdir() if p.is_file()} == {"index.html", "style.css", "README.md"}
    shown = preview.build(project)
    assert shown["found"] and "<h1>My bakery</h1>" in shown["html"] and "<style>" in shown["html"]


def test_a_webapp_and_a_python_template_seed_their_files(tmp_path: Path) -> None:
    app = Path(discover.create_project(tmp_path, "Task board", "webapp")["path"])
    assert (app / "app.js").is_file() and 'src="app.js"' in (app / "index.html").read_text()
    py = Path(discover.create_project(tmp_path, "Report tool", "python")["path"])
    ast.parse((py / "main.py").read_text())  # valid Python


def test_hostile_names_cannot_inject_markup_or_code(tmp_path: Path) -> None:
    nasty = '"><script>alert(1)</script>\'); import os; os.system("x") #'
    site = Path(discover.create_project(tmp_path, nasty + " a", "website")["path"])
    assert "<script>alert(1)</script>" not in (site / "index.html").read_text()
    py = Path(discover.create_project(tmp_path, nasty + " b", "python")["path"])
    tree = ast.parse((py / "main.py").read_text())
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assert [getattr(c.func, "id", getattr(c.func, "attr", "")) for c in calls] == ["print", "main"]


def test_no_template_means_an_empty_project_and_an_unknown_one_is_refused(tmp_path: Path) -> None:
    empty = Path(discover.create_project(tmp_path, "Plain")["path"])
    assert [p.name for p in empty.iterdir() if p.name != ".git"] == []
    with pytest.raises(WorkbenchError) as raised:
        discover.create_project(tmp_path, "Other", "../../etc")
    assert raised.value.code == "invalid_template"
    assert not (tmp_path / "other").exists()

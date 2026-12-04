"""Websites & Apps: display labels, the live preview and staging-branch editing through the workbench service."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.workspaces import WorkspaceService

HTML = '<!DOCTYPE html><html><head><link rel="stylesheet" href="style.css"></head><body><section><h1>Hi</h1></section></body></html>\n'


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fhome"))
    (tmp_path / "data").mkdir()
    home = tmp_path / "home"
    site = home / "Projects" / "my-site"
    site.mkdir(parents=True)
    (site / "index.html").write_text(HTML, encoding="utf-8")
    (site / "style.css").write_text("body { background: #000; }\n", encoding="utf-8")
    git(site, "init", "-q", "-b", "main")
    git(site, "add", "-A")
    git(site, "commit", "-qm", "first")
    cfg = {
        "storage": {"sqlite_path": str(tmp_path / "data" / "knowledge.db")},
        "workbench": {"projects_home": str(home / "Projects")},
        "models": {"roster": {}},
        "offload": {"providers": []},
    }
    store = WorkbenchStore(tmp_path / "data" / "workbench.db")
    svc = WorkbenchService(cfg, store=store, workspaces=WorkspaceService(cfg, home=home), home=home)
    svc.add_project({"path": str(site), "name": "My Site"})
    return svc, site


def card(svc):
    return svc.sites_overview(snapshot={}, probe_http=False, include_logs=False)["sites"][0]


def test_rename_changes_the_label_and_never_the_folder(env):
    svc, site = env
    result = svc.rename_site({"project": str(site), "name": "Web app"})
    assert result["name"] == "Web app"
    assert card(svc)["name"] == "Web app"
    assert card(svc)["folder"] == "my-site"
    assert site.is_dir() and not (site.parent / "Web app").exists()


def test_an_empty_name_puts_the_folder_name_back(env):
    svc, site = env
    svc.rename_site({"project": str(site), "name": "Web app"})
    svc.rename_site({"project": str(site), "name": ""})
    assert card(svc)["name"] == "My Site"


@pytest.mark.parametrize("bad", ["x" * 81, "a\nb", "a\x00b"])
def test_a_label_that_is_too_long_or_has_control_characters_is_refused(env, bad):
    svc, site = env
    with pytest.raises(WorkbenchError):
        svc.rename_site({"project": str(site), "name": bad})


def test_only_a_known_site_can_be_labelled(env, tmp_path):
    svc, _site = env
    with pytest.raises(WorkbenchError):
        svc.rename_site({"project": str(tmp_path), "name": "Nope"})


def test_a_site_without_a_server_says_why_there_is_no_preview(env):
    svc, site = env
    result = svc.site_live(str(site))
    assert result["found"] is False
    assert result["reason"] in {"no_server", "not_running"}
    assert result["note"]


def test_edits_in_staging_leave_the_live_folder_alone_and_merge_only_after_confirmation(env):
    svc, site = env
    started = svc.site_stage_start({"project": str(site)})
    assert started["branch"] == "faraday/conv-staging"
    saved = svc.save_site_page({
        "project": str(site), "staging": True, "entry": "index.html",
        "html": HTML.replace("Hi", "Changed"), "css_file": "style.css", "css": "body { background: #123; }\n",
    })
    assert saved["ok"] is True and saved["branch"] == "faraday/conv-staging"
    assert "Hi" in (site / "index.html").read_text()  # the live site is untouched
    page = svc.site_page(str(site), staging=True)
    assert "Changed" in page["html"]
    shown = svc.site_stage_diff(str(site))
    assert "index.html" in shown["files"]
    refused = svc.site_stage_merge({"project": str(site), "digest": shown["digest"], "confirm": False})
    assert refused["ok"] is False
    assert "Hi" in (site / "index.html").read_text()
    done = svc.site_stage_merge({"project": str(site), "digest": shown["digest"], "confirm": True})
    assert done["ok"] is True and done["pushed"] is False
    assert "Changed" in (site / "index.html").read_text()
    assert git(site, "remote") == ""


def test_saving_to_staging_before_it_exists_is_refused(env):
    svc, site = env
    with pytest.raises(WorkbenchError):
        svc.save_site_page({"project": str(site), "staging": True, "entry": "index.html", "html": HTML})


def test_the_new_routes_exist_and_changes_are_writes():
    from faraday_ops.control.server import READ_ROUTES, WRITE_ROUTES

    for route in ("/v1/workbench/sites/live", "/v1/workbench/sites/stage"):
        assert route in READ_ROUTES
    for route in ("/v1/workbench/sites/rename", "/v1/workbench/sites/stage/start", "/v1/workbench/sites/stage/merge", "/v1/workbench/sites/stage/discard"):
        assert route in WRITE_ROUTES

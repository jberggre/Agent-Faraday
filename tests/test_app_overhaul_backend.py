"""Hermetic tests for auto-prune retention, Jobs, Site Studio controlled branch, and workspace bar."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from faraday_ops import retention
from faraday_ops.workbench import service as service_mod
from faraday_ops.workbench import site_hub
from faraday_ops.workbench.settings import FIELDS


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def test_settings_has_auto_prune_and_model_descriptions() -> None:
    assert "retention.auto_prune.enabled" in FIELDS
    assert "retention.auto_prune.expire_days" in FIELDS
    assert "retention.auto_prune.schedule" in FIELDS
    assert FIELDS["models.roster.dispatcher.model"].description
    assert FIELDS["models.roster.architect.model"].description
    assert FIELDS["models.roster.builder.model"].description


def test_auto_prune_off_by_default_and_skips_recent(tmp_path: Path) -> None:
    projects = tmp_path / "projects"
    old_dir = projects / "old-demo"
    recent_dir = projects / "active-demo"
    old_dir.mkdir(parents=True)
    recent_dir.mkdir(parents=True)
    (old_dir / "index.html").write_text("<h1>old</h1>", encoding="utf-8")
    (recent_dir / "index.html").write_text("<h1>new</h1>", encoding="utf-8")
    now = 2_000_000_000.0
    os.utime(old_dir, (now - 45 * 86400, now - 45 * 86400))
    os.utime(recent_dir, (now - 2 * 86400, now - 2 * 86400))

    cfg_off = {"workbench": {"projects_home": str(projects)}}
    res_off = retention.prune_stale_workspaces(cfg_off, apply=True, now=now)
    assert res_off["enabled"] is False
    assert old_dir.exists()

    cfg_on = {
        "workbench": {"projects_home": str(projects)},
        "retention": {"auto_prune": {"enabled": True, "expire_days": 30, "schedule": "weekly"}},
    }
    res_on = retention.prune_stale_workspaces(cfg_on, apply=True, now=now)
    assert res_on["enabled"] is True
    assert res_on["removed"] == 1
    assert not old_dir.exists()
    assert recent_dir.exists()


def test_site_studio_inlined_css_and_controlled_branch(tmp_path: Path) -> None:
    site = tmp_path / "demo-site"
    site.mkdir()
    (site / "style.css").write_text("body { background: #112233; }", encoding="utf-8")
    (site / "index.html").write_text(
        '<!DOCTYPE html><html><head><link rel="stylesheet" href="style.css"></head><body><h1>Hi</h1></body></html>',
        encoding="utf-8",
    )
    _git(site, "init", "-b", "main")
    _git(site, "config", "user.email", "test@example.invalid")
    _git(site, "config", "user.name", "Test")
    _git(site, "add", "-A")
    _git(site, "commit", "-m", "init")

    class _Store:
        def list_projects(self) -> list[dict]:
            return [{"path": str(site), "name": "demo-site"}]

    cfg = {"offload": {"cwd_roots": [str(tmp_path)]}, "workbench": {"projects_home": str(tmp_path)}}
    page = site_hub.read_site_page(cfg, _Store(), None, tmp_path, str(site))
    assert "#112233" in page["inlined_css"]
    assert page["branch"] == "main"

    saved = site_hub.save_site_page(
        cfg,
        _Store(),
        None,
        tmp_path,
        {
            "project": str(site),
            "entry": "index.html",
            "html": "<!DOCTYPE html><html><head></head><body><h1>Updated</h1></body></html>",
            "css_file": "style.css",
            "css": "body { color: #fff; }",
            "controlled_branch": True,
        },
    )
    assert saved["ok"] is True
    assert saved["branch"] == "faraday/site-studio"
    assert saved["all_passed"] is True
    assert any(c["name"] == "HTML structure" and c["ok"] for c in saved["checks"])


def test_jobs_and_project_scripts(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    cfg = {
        "paths": {"data_dir": str(tmp_path / "data")},
        "offload": {"cwd_roots": [str(tmp_path)]},
        "workbench": {"projects_home": str(tmp_path)},
    }
    wb = service_mod.WorkbenchService.__new__(service_mod.WorkbenchService)
    wb.cfg = cfg
    wb.workspace_service = None

    created = wb.create_job(
        {
            "kind": "side",
            "prompt": "Check portal orders",
            "website_url": "https://example.com",
            "drive_enabled": True,
            "walkthrough_mode": True,
            "count_gpu": False,
        }
    )
    assert created["ok"] is True
    job_id = created["job"]["id"]
    assert len(created["side_jobs"]) == 1
    toggled = wb.toggle_job_gpu({"id": job_id, "count_gpu": True})
    assert toggled["side_jobs"][0]["count_gpu"] is True

    scripts = wb.add_project_script({"project": str(proj), "name": "hello", "cmd": "echo hi"})
    assert scripts["scripts"][0]["name"] == "hello"
    ran = wb.run_project_script({"project": str(proj), "name": "hello"})
    assert ran["ok"] is True
    assert "hi" in ran["stdout"]


def test_auto_prune_keeps_a_project_whose_nested_file_was_edited_recently(tmp_path: Path) -> None:
    """A folder's own mtime only changes when its direct entries change, not when a file deep inside is edited."""
    projects = tmp_path / "projects"
    busy = projects / "busy-demo"
    (busy / "src" / "deep").mkdir(parents=True)
    work = busy / "src" / "deep" / "app.js"
    work.write_text("let x = 1;", encoding="utf-8")
    now = 2_000_000_000.0
    old = now - 90 * 86400
    os.utime(busy, (old, old))
    os.utime(busy / "src", (old, old))
    os.utime(busy / "src" / "deep", (old, old))
    os.utime(work, (now - 86400, now - 86400))
    cfg = {
        "workbench": {"projects_home": str(projects)},
        "retention": {"auto_prune": {"enabled": True, "expire_days": 30}},
    }
    report = retention.prune_stale_workspaces(cfg, apply=True, now=now)
    assert report["removed"] == 0
    assert work.exists()


def test_open_project_editor_launches_only_a_known_editor(tmp_path: Path, monkeypatch) -> None:
    """The editor name comes from the request body, so it must not pick any program on PATH."""
    proj = tmp_path / "proj"
    proj.mkdir()
    wb = service_mod.WorkbenchService.__new__(service_mod.WorkbenchService)
    wb.cfg = {}
    wb.workspace_service = None
    launched: list[list[str]] = []
    monkeypatch.setattr(service_mod.subprocess, "Popen", lambda argv, **_kw: launched.append(list(argv)))
    monkeypatch.setattr(service_mod.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")

    try:
        wb.open_project_editor({"project": str(proj), "editor": "sh"})
    except service_mod.WorkbenchError as exc:
        assert exc.code == "editor_not_found"
    assert launched == []

    result = wb.open_project_editor({"project": str(proj), "editor": "cursor"})
    assert result["ok"] is True
    assert launched == [["/usr/bin/cursor", str(proj.resolve())]]


def test_project_git_status_does_not_run_a_program_the_repository_names(tmp_path: Path) -> None:
    """A project's .git/config can name core.fsmonitor; reading its status must not run that program."""
    proj = tmp_path / "proj"
    proj.mkdir()
    _git(proj, "init", "-q")
    marker = tmp_path / "ran-marker"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    hook.chmod(0o755)
    _git(proj, "config", "core.fsmonitor", str(hook))
    (proj / "a.txt").write_text("x", encoding="utf-8")
    wb = service_mod.WorkbenchService.__new__(service_mod.WorkbenchService)
    wb.cfg = {}
    wb.workspace_service = None

    status = wb.project_git_status(str(proj))

    assert status["is_git"] is True
    assert status["changed"] == 1
    assert not marker.exists()

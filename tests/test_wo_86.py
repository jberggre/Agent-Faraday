"""Test for WO-86: save_site_page must not run npm test.

A site whose test script writes a marker file: saving the site creates no
marker unless the script approval was granted (which it is not in this test).
"""

from __future__ import annotations

import json
from pathlib import Path

from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.workspaces import WorkspaceService


def _make_site(tmp_path: Path, has_test_script: bool = False) -> Path:
    """Create a minimal site directory under tmp_path and return its path."""
    home = tmp_path / "home"
    projects_home = home / "Projects"
    site_dir = projects_home / "test-site-wo86"
    site_dir.mkdir(parents=True)

    (site_dir / "index.html").write_text(
        "<!DOCTYPE html><html><body><h1>WO-86</h1></body></html>\n",
        encoding="utf-8",
    )

    if has_test_script:
        # package.json with a test script that writes a marker file
        pkg = {
            "name": "test-site-wo86",
            "scripts": {
                "test": "echo marker > wo86_marker"
            }
        }
        (site_dir / "package.json").write_text(
            json.dumps(pkg), encoding="utf-8"
        )

    return site_dir


def _make_service(tmp_path: Path) -> WorkbenchService:
    """Build a WorkbenchService with isolated storage."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    home = tmp_path / "home"

    cfg = {
        "storage": {"sqlite_path": str(data_dir / "knowledge.db")},
        "workbench": {"projects_home": str(home / "Projects")},
        "models": {"roster": {}},
        "offload": {"providers": []},
    }
    store = WorkbenchStore(data_dir / "workbench.db")
    ws = WorkspaceService(cfg, home=home)
    return WorkbenchService(cfg, store=store, workspaces=ws, home=home)


def test_save_site_page_does_not_run_npm_test(tmp_path: Path) -> None:
    """Saving a site must not execute its npm test script.

    WO-86 defect: save_site_page called subprocess.run(["npm", "test"])
    without approval or sandbox. The fix removes that call entirely.
    """
    site_dir = _make_site(tmp_path, has_test_script=True)
    # npm runs the script with the site folder as its working directory.
    marker = site_dir / "wo86_marker"
    svc = _make_service(tmp_path)

    saved = svc.save_site_page(
        {
            "project": str(site_dir),
            "entry": "index.html",
            "html": "<!DOCTYPE html><html><body><h1>Updated</h1></body></html>\n",
        }
    )

    assert saved["ok"] is True

    # The marker file must NOT have been created — npm test was not run.
    assert not marker.exists(), (
        "npm test was executed during save_site_page; WO-86 not fixed"
    )


def test_save_site_page_without_package_json_works_normally(tmp_path: Path) -> None:
    """A site without package.json should still save correctly."""
    site_dir = _make_site(tmp_path, has_test_script=False)
    svc = _make_service(tmp_path)

    saved = svc.save_site_page(
        {
            "project": str(site_dir),
            "entry": "index.html",
            "html": "<!DOCTYPE html><html><body><h1>OK</h1></body></html>\n",
        }
    )

    assert saved["ok"] is True
    content = (site_dir / "index.html").read_text(encoding="utf-8")
    assert "<h1>OK</h1>" in content


def test_save_site_page_with_package_json_no_test_script_works(tmp_path: Path) -> None:
    """A site with package.json but no test script should still save correctly."""
    pkg = {"name": "test-site-no-test", "scripts": {}}
    home = tmp_path / "home"
    projects_home = home / "Projects"
    site_dir = projects_home / "no-test-site"
    site_dir.mkdir(parents=True)
    (site_dir / "index.html").write_text(
        "<!DOCTYPE html><html><body><h1>No Test</h1></body></html>\n",
        encoding="utf-8",
    )
    (site_dir / "package.json").write_text(
        json.dumps(pkg), encoding="utf-8"
    )

    svc = _make_service(tmp_path)

    saved = svc.save_site_page(
        {
            "project": str(site_dir),
            "entry": "index.html",
            "html": "<!DOCTYPE html><html><body><h1>Updated</h1></body></html>\n",
        }
    )

    assert saved["ok"] is True

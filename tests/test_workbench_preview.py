"""The static-page preview: finds the page, inlines local files, and never reads outside the project."""

from __future__ import annotations

import base64
from pathlib import Path

import threading

import pytest

from faraday_ops.control import server as control_server
from faraday_ops.workbench import preview
from faraday_ops.workbench.errors import WorkbenchError
from test_workbench_projects import request
from test_workbench_setup import service  # noqa: F401  (a fixture)


def _site(tmp_path: Path) -> Path:
    project = tmp_path / "site"
    project.mkdir()
    (project / "style.css").write_text("body { color: red; }")
    (project / "app.js").write_text("document.title = '</script>x';")
    (project / "pic.png").write_bytes(b"\x89PNG-fake")
    (project / "index.html").write_text(
        '<html><head><link rel="stylesheet" href="style.css"><script src="app.js"></script></head>'
        '<body><img src="pic.png"><img src="https://example.com/x.png"></body></html>'
    )
    return project


def test_a_project_without_a_page_says_so(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert preview.build(empty)["found"] is False


def test_detect_node_dev_server_from_package_scripts(tmp_path: Path) -> None:
    project = tmp_path / "node"
    project.mkdir()
    (project / "package.json").write_text(
        '{"scripts":{"dev":"vite --host","start":"vite"}}'
    )
    detected = preview.detect_dev_server(project)
    assert detected == {
        "kind": "node",
        "command": "npm run dev",
        "entry": "package.json",
    }
    result = preview.build(project)
    assert result["found"] is False
    assert result["dev_server"] == detected
    assert "npm run dev" in result["note"]


def test_detect_python_dev_server_entrypoints(tmp_path: Path) -> None:
    project = tmp_path / "python"
    project.mkdir()
    (project / "server.py").write_text("print('hello')")
    assert preview.detect_dev_server(project) == {
        "kind": "python",
        "command": "python server.py",
        "entry": "server.py",
    }


def test_detect_python_manage_server_entrypoint(tmp_path: Path) -> None:
    project = tmp_path / "django"
    project.mkdir()
    (project / "manage.py").write_text("print('hello')")
    assert preview.detect_dev_server(project) == {
        "kind": "python",
        "command": "python manage.py runserver",
        "entry": "manage.py",
    }


def test_local_css_js_and_images_are_inlined_and_remote_ones_left_alone(tmp_path: Path) -> None:
    out = preview.build(_site(tmp_path))
    html = out["html"]
    assert out["found"] and out["entry"] == "index.html"
    assert "<style>body { color: red; }</style>" in html
    assert "<\\/script" in html and "</script>x" not in html  # a script cannot close its own tag early
    assert "data:image/png;base64," + base64.b64encode(b"\x89PNG-fake").decode() in html
    assert 'src="https://example.com/x.png"' in html
    assert sorted(out["inlined"]) == ["app.js", "pic.png", "style.css"]


def test_the_page_is_found_in_a_build_folder(tmp_path: Path) -> None:
    project = tmp_path / "p"
    (project / "dist").mkdir(parents=True)
    (project / "dist" / "index.html").write_text("<p>built</p>")
    assert preview.build(project)["entry"] == "dist/index.html"


def test_nothing_outside_the_project_is_ever_read(tmp_path: Path) -> None:
    secret = tmp_path / "secret.css"
    secret.write_text("TOP-SECRET")
    project = tmp_path / "p"
    project.mkdir()
    (project / "escape.css").symlink_to(secret)
    (project / "index.html").write_text(
        '<link rel="stylesheet" href="../secret.css"><link rel="stylesheet" href="escape.css">'
        '<link rel="stylesheet" href="/etc/hostname"><link rel="stylesheet" href="file:///etc/hostname">'
    )
    out = preview.build(project)
    assert "TOP-SECRET" not in out["html"] and out["inlined"] == []
    assert out["html"].count("<link") == 4  # every reference stays a plain link, never replaced by contents


def test_a_large_file_is_skipped_and_reported(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(preview, "MAX_FILE_BYTES", 10)
    project = _site(tmp_path)
    out = preview.build(project)
    assert "style.css" not in out["inlined"] and "app.js" not in out["inlined"]
    assert {"style.css (too large)", "app.js (too large)"} <= set(out["skipped"])
    assert "<link" in out["html"]  # a skipped stylesheet stays a plain link


def test_the_service_previews_an_approved_folder_and_refuses_any_other(service) -> None:  # noqa: F811
    workbench, _store, root = service
    (root / "index.html").write_text("<p>hello</p>")
    assert workbench.preview(str(root))["html"] == "<p>hello</p>"
    for outside in ("/etc", "../..", ""):
        with pytest.raises(WorkbenchError) as raised:
            workbench.preview(outside)
        assert raised.value.status == 400


def test_the_preview_route_needs_the_token_and_passes_the_project(service, tmp_path: Path) -> None:  # noqa: F811
    workbench, _store, root = service
    (root / "index.html").write_text("<p>routed</p>")
    socket_path, token_path = tmp_path / "control.sock", tmp_path / "control.token"
    server = control_server.make_server(
        {}, socket_path=socket_path, token_path=token_path, snapshot_fn=lambda _cfg: {"ok": True}, workbench=workbench
    )
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        route = f"/v1/workbench/preview?project={root}"
        assert request(socket_path, route, "")[0] == 401
        status, payload = request(socket_path, route, token)
        assert status == 200 and payload["html"] == "<p>routed</p>"
        assert request(socket_path, "/v1/workbench/preview?project=/etc", token)[0] == 400
    finally:
        server.shutdown()


def test_a_page_that_is_a_symlink_out_of_the_project_is_not_shown(tmp_path: Path) -> None:
    secret = tmp_path / "secret.html"
    secret.write_text("TOP-SECRET")
    project = tmp_path / "p"
    project.mkdir()
    (project / "index.html").symlink_to(secret)
    out = preview.build(project)
    assert out["found"] is False and "TOP-SECRET" not in out["html"]

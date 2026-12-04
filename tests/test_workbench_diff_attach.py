import base64
import subprocess

import pytest

from faraday_ops.control.server import READ_ROUTES, WRITE_ROUTES
from faraday_ops.workbench import ConversationIndex, WorkbenchStore
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.workspaces import WorkspaceService


def make_service(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    store = WorkbenchStore(tmp_path / "workbench.db")
    store.migrate()
    workspaces = WorkspaceService(
        {}, roots=[str(project)], repo_root=tmp_path
    )
    service = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=workspaces,
    )
    return service, project


def test_diff_routes_are_registered():
    assert "/v1/workbench/diff" in READ_ROUTES
    assert "/v1/workbench/projects/attach" in WRITE_ROUTES


def test_diff_tracks_modified_and_untracked_files(tmp_path):
    service, project = make_service(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=project)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=project)
    (project / "tracked.txt").write_text("before\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=project, check=True)
    subprocess.run(["git", "commit", "-qm", "initial"], cwd=project, check=True)

    (project / "tracked.txt").write_text("after\n", encoding="utf-8")
    modified = service.diff(str(project), "tracked.txt")
    assert modified["ok"] is True
    assert "-before" in modified["diff"]
    assert "+after" in modified["diff"]

    (project / "new.txt").write_text("one\ntwo\n", encoding="utf-8")
    untracked = service.diff(str(project), "new.txt")
    assert untracked["diff"] == "+one\n+two"


def test_diff_rejects_escape_and_attachment_is_sanitized(tmp_path):
    service, project = make_service(tmp_path)
    for bad in ("../outside.txt", "/tmp/outside.txt"):
        with pytest.raises(WorkbenchError) as error:
            service.diff(str(project), bad)
        assert error.value.status == 400

    payload = base64.b64encode(b"png-data").decode("ascii")
    attached = service.attach_image(str(project), "../shot.png", payload)
    assert attached == {"ok": True, "path": ".faraday_attachments/shot.png"}
    assert (project / ".faraday_attachments" / "shot.png").read_bytes() == b"png-data"

    with pytest.raises(WorkbenchError) as error:
        service.attach_image(str(project), "notes.txt", payload)
    assert error.value.status == 400


def test_attach_image_rejects_symlinked_dir_and_symlink_targets(tmp_path):
    service, project = make_service(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    payload = base64.b64encode(b"png-data").decode("ascii")

    (project / ".faraday_attachments").symlink_to(outside, target_is_directory=True)
    with pytest.raises(WorkbenchError) as error:
        service.attach_image(str(project), "shot.png", payload)
    assert error.value.status == 400
    assert not (outside / "shot.png").exists()

    (project / ".faraday_attachments").unlink()
    attachments = project / ".faraday_attachments"
    attachments.mkdir()
    outside_file = outside / "target.png"
    (attachments / "shot.png").symlink_to(outside_file)
    with pytest.raises(WorkbenchError) as error:
        service.attach_image(str(project), "shot.png", payload)
    assert error.value.status == 400
    assert not outside_file.exists()

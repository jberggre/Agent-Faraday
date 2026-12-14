"""A guarded project's work stays hidden and cannot be taken until a cloud reviewer approves that exact change."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from faraday_ops import paths
from faraday_ops.workbench import copy_review as cr
from faraday_ops.workbench.errors import WorkbenchError

D1, D2 = "d" * 40, "e" * 40


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "proj"
    folder.mkdir()
    return folder


def cfg_for(project, providers=None):
    out = {"workbench": {"guarded_projects": [str(project)]}}
    if providers:
        out["workbench"]["copy_review"] = {"providers": providers}
    return out


CLOUD = SimpleNamespace(family="github", local_gpu=False)
LOCAL = SimpleNamespace(family="local", local_gpu=False)
GPU = SimpleNamespace(family="google", local_gpu=True)


def known(**found):
    return lambda _cfg: found


def runner(*answers):
    calls = []
    queue = list(answers)

    def run(cfg, name, prompt, **kw):
        calls.append((name, prompt, kw))
        return queue.pop(0)

    run.calls = calls
    return run


def test_an_unlisted_project_is_not_guarded(project, tmp_path):
    assert not cr.guarded({}, project)
    assert cr.status({}, project, D1)["approved"] is True
    cr.require({}, project, D1)
    assert cr.guarded(cfg_for(project), project)
    assert not cr.guarded(cfg_for(project), tmp_path)


def test_nothing_is_approved_until_reviewed(project):
    cfg = cfg_for(project)
    assert cr.status(cfg, project, D1)["approved"] is False
    with pytest.raises(WorkbenchError) as raised:
        cr.require(cfg, project, D1)
    assert raised.value.code == "review_required" if hasattr(raised.value, "code") else True


def test_an_approval_is_for_that_exact_change_only(project):
    cfg = cfg_for(project, ["rev"])
    ask = runner({"ok": True, "stdout": "VERDICT: APPROVE\nlooks fine"})
    done = cr.review(cfg, project, D1, "diff --git a b", False, str(project), runner=ask, providers=known(rev=CLOUD))
    assert done["approved"] and done["provider"] == "rev"
    cr.require(cfg, project, D1)
    with pytest.raises(WorkbenchError):
        cr.require(cfg, project, D2)
    assert ask.calls[0][2]["state"] == "review"
    assert "diff --git a b" in ask.calls[0][1]


def test_a_rejection_does_not_approve(project):
    cfg = cfg_for(project, ["rev"])
    ask = runner({"ok": True, "stdout": "VERDICT: REJECT\nsecret in file"})
    done = cr.review(cfg, project, D1, "d", False, str(project), runner=ask, providers=known(rev=CLOUD))
    assert done["verdict"] == "reject" and not done["approved"]
    with pytest.raises(WorkbenchError):
        cr.require(cfg, project, D1)


@pytest.mark.parametrize("said", ["Sure! VERDICT: APPROVE", "APPROVE", "", "The change is fine.\nVERDICT: APPROVE"])
def test_only_a_first_line_verdict_counts(project, said):
    cfg = cfg_for(project, ["rev"])
    ask = runner({"ok": True, "stdout": said})
    done = cr.review(cfg, project, D1, "d", False, str(project), runner=ask, providers=known(rev=CLOUD))
    assert done["approved"] is False and done["tried"]
    assert cr.status(cfg, project, D1)["approved"] is False


def test_a_local_or_gpu_model_is_never_the_cloud_reviewer(project):
    cfg = cfg_for(project, ["a", "b", "c"])
    ask = runner({"ok": True, "stdout": "VERDICT: APPROVE"})
    done = cr.review(cfg, project, D1, "d", False, str(project), runner=ask, providers=known(a=LOCAL, b=GPU, c=CLOUD))
    assert done["approved"] and done["provider"] == "c"
    assert [call[0] for call in ask.calls] == ["c"]


def test_the_next_reviewer_is_asked_when_one_fails(project):
    cfg = cfg_for(project, ["a", "b"])
    ask = runner({"ok": False, "reason": "needs sign-in"}, {"ok": True, "stdout": "VERDICT: APPROVE"})
    done = cr.review(cfg, project, D1, "d", False, str(project), runner=ask, providers=known(a=CLOUD, b=CLOUD))
    assert done["approved"] and done["provider"] == "b"


def test_a_change_too_large_to_read_in_full_is_not_approved(project):
    cfg = cfg_for(project, ["rev"])
    ask = runner()
    done = cr.review(cfg, project, D1, "d", True, str(project), runner=ask, providers=known(rev=CLOUD))
    assert done["approved"] is False and ask.calls == []


def test_an_unguarded_project_or_empty_change_is_refused(project, tmp_path):
    with pytest.raises(WorkbenchError):
        cr.review({}, project, D1, "d", False, str(project))
    with pytest.raises(WorkbenchError):
        cr.review(cfg_for(project), project, D1, "  ", False, str(project))


def test_the_review_record_is_private_and_bounded(project):
    cfg = cfg_for(project, ["rev"])
    for n in range(cr.KEEP + 5):
        cr._keep(project, f"{n:040d}", "approve", "rev", "ok")
    assert len(cr._read()) == cr.KEEP
    assert (cr._file().stat().st_mode & 0o777) == 0o600
    assert cr.status(cfg, project, f"{cr.KEEP + 4:040d}")["approved"] is True

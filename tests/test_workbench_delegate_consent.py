"""Sending a prompt to a cloud helper needs the owner's yes once per project."""
from __future__ import annotations

import stat

from faraday_ops.workbench import consent, driver


class FakeRuntime:
    def __init__(self, approvals):
        self._approvals = approvals
        self.approved = []
        self.polls = 0
        self.cfg = {}

    def inspect(self, run_id):
        self.polls += 1
        status = "running" if self.polls < 2 else "succeeded"
        return {"run": {"status": status, "workspace": self.workspace}, "events": [], "approvals": self._approvals}

    def events(self, run_id, after=0):
        return {"ok": True, "events": []}

    def approve(self, run_id, approval_id, decision):
        self.approved.append((approval_id, decision))

    def cancel(self, run_id):
        pass


def _cfg(tmp_path, **delegate):
    return {"data_dir": str(tmp_path / "data"), "workbench": {"delegate": delegate}}


def test_a_grant_is_remembered_for_that_project_and_helper_only(tmp_path):
    cfg = _cfg(tmp_path)
    assert not consent.granted(cfg, "/work/a", "copilot")
    consent.grant(cfg, "/work/a", "copilot")
    assert consent.granted(cfg, "/work/a", "copilot")
    assert not consent.granted(cfg, "/work/b", "copilot")
    assert not consent.granted(cfg, "/work/a", "opencode")
    path = consent.path(cfg)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_antigravity_is_never_remembered(tmp_path):
    cfg = _cfg(tmp_path)
    consent.grant(cfg, "/work/a", "antigravity")
    assert not consent.granted(cfg, "/work/a", "antigravity")


def _approval(target="ask:copilot"):
    return {"id": "ap1", "status": "pending", "kind": "delegate", "tool": "delegate", "target": target}


def _drive(cfg, approval, workspace="/work/a"):
    runtime = FakeRuntime([approval])
    runtime.cfg = cfg
    runtime.workspace = workspace
    refused: list[str] = []
    driver.drive(runtime, "r1", approve="sandboxed", refused=refused, timeout_s=5)
    return runtime, refused


def test_unattended_delegation_asks_first_by_default(tmp_path):
    runtime, refused = _drive(_cfg(tmp_path), _approval())
    assert runtime.approved == [("ap1", "skip")]
    assert any("approval" in item for item in refused)


def test_unattended_delegation_runs_after_a_remembered_yes(tmp_path):
    cfg = _cfg(tmp_path)
    consent.grant(cfg, "/work/a", "copilot")
    runtime, refused = _drive(cfg, _approval())
    assert runtime.approved == [("ap1", True)]
    assert refused == []


def test_antigravity_asks_every_time_even_with_a_grant_on_file(tmp_path):
    cfg = _cfg(tmp_path)
    consent.grant(cfg, "/work/a", "antigravity")
    runtime, _ = _drive(cfg, _approval("ask:antigravity"))
    assert runtime.approved == [("ap1", "skip")]


def test_an_explicit_all_still_means_all(tmp_path):
    runtime, _ = _drive(_cfg(tmp_path, auto_approve="all"), _approval("ask:antigravity"))
    assert runtime.approved == [("ap1", True)]


def test_a_read_only_grant_does_not_cover_writing(tmp_path):
    cfg = _cfg(tmp_path)
    consent.grant(cfg, "/work/a", "copilot")
    assert consent.granted(cfg, "/work/a", "copilot")
    assert consent.granted(cfg, "/work/a", "copilot", "ask")
    assert not consent.granted(cfg, "/work/a", "copilot", "build")
    consent.grant(cfg, "/work/a", "copilot", "build")
    assert consent.granted(cfg, "/work/a", "copilot", "build")
    assert not consent.granted(cfg, "/work/b", "copilot", "build")

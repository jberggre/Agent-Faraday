"""From a found problem to a card, applied and undone, with real git and the real sandbox."""
from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from faraday_ops.improve import apply as apply_mod
from faraday_ops.improve import change, report
from faraday_ops.improve import cycle as cycle_mod
from faraday_ops.improve.store import OpportunityStore
from faraday_ops.workbench import sandbox

PLAN = {
    "limit": "too long", "cause": "repeats", "options": ["shorten", "leave"], "chosen": "shorten", "risk": "low",
    "wrong_if": "it grows", "files": ["notes.txt"],
    "measure": {
        "argv": ["python3", "-c", "print(sum(1 for _ in open('notes.txt', encoding='utf-8')))"], "direction": "lower",
    },
    "checks": [["python3", "check.py"]],
}


def git(project: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "notes.txt").write_text("one\none\none\ntwo\n")
    (root / "check.py").write_text("assert 'two' in open('notes.txt').read()\n")
    git(root, "init", "-q", "-b", "work")
    git(root, "config", "user.name", "Owner")
    git(root, "config", "user.email", "owner@example.com")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    return root


def run(tmp_path, monkeypatch, project, replies, plan=None, private=False):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cycle_mod.config_mod, "data_dir", lambda _cfg: tmp_path / "data")
    (tmp_path / "data").mkdir(exist_ok=True)
    found = {
        "project": str(project), "kind": "failed_run", "cause": "failed:step_budget", "title": "Shorten the notes",
        "evidence": {"count": 3, "ids": ["a"], "reasons": ["step_budget"]}, "score": 3, "weight": 1, "local_only": private,
    }
    monkeypatch.setattr(
        cycle_mod.improve_scan_mod, "scan", lambda *_a: {"opportunities": [found], "problems": [], "skipped": []}
    )
    queue = OpportunityStore(tmp_path / "improve.db")
    asked, answers = [], list(replies)

    def ask(_cfg, prompt, **kwargs):
        asked.append((prompt, kwargs))
        return answers.pop(0)

    chosen = plan or PLAN
    result = cycle_mod.cycle(
        {"improve": {"enabled": True}}, now=datetime.now(UTC), store=queue, ask=ask,
        research_runner=lambda *_a, **_k: {"ok": True, "findings": []},
        plan_runner=lambda *_a, **_k: {"ok": True, "plan": chosen, "seat": ""},
    )
    return queue, queue.list()[0], asked, result


def answer(text, path="notes.txt"):
    return json.dumps({"files": [{"path": path, "content": text}]})


needs_sandbox = pytest.mark.skipif(not sandbox.available(), reason="bubblewrap is not usable here")


@needs_sandbox
def test_a_found_problem_becomes_a_card_that_applies_and_undoes(tmp_path, monkeypatch, project):
    base = git(project, "rev-parse", "HEAD")
    queue, row, asked, result = run(tmp_path, monkeypatch, project, ["```json\n" + answer("one\ntwo\n") + "\n```"])
    assert row["state"] == "ready", (row["history"][-1], result["failures"])
    assert "one\none\none" in asked[0][0], "the model is shown the file"
    assert (row["card"]["before"], row["card"]["after"]) == (4, 2)
    assert (project / "notes.txt").read_text() == "one\none\none\ntwo\n" and git(project, "rev-parse", "HEAD") == base
    page = report.report({}, "nightly", store=queue)
    assert "4 -> 2" in json.dumps(page)
    assert json.loads((tmp_path / "data" / "improve-nightly-latest.json").read_text())["completed"] == 1

    apply_mod.apply(queue, row["id"], queue.issue_approval(row["id"]))
    assert (project / "notes.txt").read_text() == "one\ntwo\n"
    assert git(project, "status", "--porcelain") == "" and git(project, "rev-parse", "HEAD~1") == base
    said = git(project, "log", "-1", "--format=%an <%ae> %B")
    assert said.startswith("Owner <owner@example.com> Shorten the notes") and "Co-Authored" not in said

    apply_mod.undo(queue, row["id"])
    assert (project / "notes.txt").read_text() == "one\none\none\ntwo\n"
    assert git(project, "rev-parse", "HEAD") == base and git(project, "status", "--porcelain") == ""
    assert queue.get(row["id"])["state"] == "undone"


@needs_sandbox
def test_a_change_that_breaks_a_check_is_tried_once_more_and_then_fails(tmp_path, monkeypatch, project):
    queue, row, asked, _ = run(tmp_path, monkeypatch, project, [answer("one\n"), answer("one\n")])
    assert row["state"] == "failed" and "regressed" in row["history"][-1]["why"]
    assert len(asked) == 2 and "failed" in asked[1][0] and "one\none\none" in asked[1][0]
    assert git(project, "status", "--porcelain") == ""


@pytest.mark.parametrize(
    "reply", ["no idea", answer("x\n", "other.txt"), answer("x\n", "../up.txt"), json.dumps({"files": []}),
              json.dumps({"files": [{"path": "notes.txt", "content": 5}]}), answer("one\none\none\ntwo\n")],
)
def test_a_useless_answer_fails_plainly(tmp_path, monkeypatch, project, reply):
    queue, row, _asked, _ = run(tmp_path, monkeypatch, project, [reply, reply])
    assert row["state"] == "failed"


def test_the_diff_is_worked_out_here(project):
    old = change.read_files(project, git(project, "rev-parse", "HEAD"), ["notes.txt"])
    made = change.diff(old, {"notes.txt": "zero\none\none\ntwo"})
    done = subprocess.run(["git", "-C", str(project), "apply", "--check"], input=made, text=True, capture_output=True, check=False)
    assert done.returncode == 0, done.stderr
    with pytest.raises(change.ChangeError, match="not in the commit"):
        change.read_files(project, git(project, "rev-parse", "HEAD"), ["missing.txt"])


def test_an_edit_the_owner_has_not_committed_is_not_shown(project):
    (project / "notes.txt").write_text("private half-written thought")
    assert "half-written" not in str(change.read_files(project, git(project, "rev-parse", "HEAD"), ["notes.txt"]))

"""The cycle keeps what its trials measured, and tells the planner when asked to."""
from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from faraday_ops.improve import apply as apply_mod
from faraday_ops.improve import cycle as cycle_mod
from faraday_ops.improve import change, lessons, plan_stage
from faraday_ops.improve.store import OpportunityStore, StoreError
from tests.test_improve_end_to_end import PLAN, answer, git, needs_sandbox, project  # noqa: F401
from tests.test_improve_lessons import result as trial_result

BREAKS, WORKS = answer("one\n"), answer("one\ntwo\n")


class Setup:
    def __init__(self, tmp_path, monkeypatch, root):
        monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
        monkeypatch.setattr(cycle_mod.config_mod, "data_dir", lambda _cfg: tmp_path / "data")
        (tmp_path / "data").mkdir(exist_ok=True)
        self.monkeypatch, self.root = monkeypatch, root
        self.queue = OpportunityStore(tmp_path / "improve.db")
        self.store = lessons.LessonStore(tmp_path / "data" / "improve-lessons.db")
        self.kwargs: list[dict] = []
        self.chosen = PLAN

    def remember(self, chosen="earlier", reason="a check regressed", private=False):
        item = {
            "id": "old", "project": str(self.root), "kind": "failed_run", "cause": "failed:step_budget",
            "local_only": private,
        }
        return self.store.record(
            item, {**PLAN, "chosen": chosen}, trial_result(reason), now=datetime(2026, 11, 1, tzinfo=UTC)
        )

    def run(self, replies, *, show=None, cause="failed:step_budget", private=False, budget=None, **more):
        found = {
            "project": str(self.root), "kind": "failed_run", "cause": cause, "title": f"Shorten the notes {cause}",
            "evidence": {"count": 3, "ids": ["a"], "reasons": ["step_budget"]}, "score": 3, "weight": 1,
            "local_only": private,
        }
        self.monkeypatch.setattr(
            cycle_mod.improve_scan_mod, "scan", lambda *_a: {"opportunities": [found], "problems": [], "skipped": []}
        )
        answers = list(replies)

        def planner(_cfg, _item, **kwargs):
            self.kwargs.append(kwargs)
            return {"ok": True, "plan": self.chosen, "seat": ""}

        improve = {"enabled": True, **({} if show is None else {"show_lessons": show})}
        done = cycle_mod.cycle(
            {"improve": improve}, now=datetime.now(UTC), store=self.queue, budget=budget,
            ask=lambda *_a, **_k: answers.pop(0), plan_runner=planner,
            research_runner=lambda *_a, **_k: {"ok": True, "findings": []}, **more,
        )
        row = next(r for r in self.queue.list() if r["title"].endswith(cause))
        return row, done


@pytest.fixture
def setup(tmp_path, monkeypatch, project):  # noqa: F811
    return Setup(tmp_path, monkeypatch, project)


@needs_sandbox
def test_a_failed_trial_is_remembered(setup):
    setup.run([BREAKS, BREAKS])
    assert [(r["verdict"], r["reason"], r["times"]) for r in setup.store.list()] == [("hurt", "a check regressed", 1)]
    assert setup.store.list()[0]["project"] == str(Path(setup.root).resolve())


@needs_sandbox
def test_a_second_try_that_works_is_one_lesson(setup):
    row, _ = setup.run([BREAKS, WORKS])
    assert row["state"] == "ready"
    saved = setup.store.list()
    assert [(r["verdict"], r["first_failure"]) for r in saved] == [("helped", "a check regressed")]
    assert (saved[0]["before"], saved[0]["after"], saved[0]["opportunity_id"]) == (4, 2, row["id"])


def test_a_useless_answer_teaches_nothing(setup):
    setup.run(["no idea", "no idea"])
    assert setup.store.list() == []


@needs_sandbox
def test_a_useless_second_answer_does_not_hide_what_the_first_measured(setup):
    setup.run([BREAKS, "no idea"])
    assert [(r["verdict"], r["reason"]) for r in setup.store.list()] == [("hurt", "a check regressed")]


@pytest.mark.parametrize("show", [None, False, "yes"])
def test_lessons_are_not_shown_unless_asked_for(setup, show):
    setup.remember()
    setup.run(["no idea", "no idea"], show=show)
    assert "lessons" not in setup.kwargs[0]


@needs_sandbox
def test_shown_lessons_reach_the_planner_and_are_counted(setup):
    old = setup.remember()
    setup.run([WORKS], show=True)
    assert "tried: earlier" in setup.kwargs[0]["lessons"] and "a check regressed" in setup.kwargs[0]["lessons"]
    kept = next(r for r in setup.store.list() if r["id"] == old)
    assert (kept["shown"], kept["shown_ok"]) == (1, 1)


@needs_sandbox
def test_a_shown_lesson_that_did_not_help_is_counted_too(setup):
    old = setup.remember()
    setup.run([BREAKS, BREAKS], show=True)
    kept = next(r for r in setup.store.list() if r["id"] == old)
    assert (kept["shown"], kept["shown_ok"]) == (1, 0)


def test_a_shown_lesson_counts_nothing_when_nothing_was_measured(setup):
    old = setup.remember()
    setup.run(["no idea", "no idea"], show=True)
    assert next(r for r in setup.store.list() if r["id"] == old)["shown"] == 0


@needs_sandbox
def test_a_planned_item_that_waits_for_the_next_cycle_still_counts_its_lessons(setup, tmp_path):
    old = setup.remember()
    stop = tmp_path / "data" / "STOP"

    def stopped(*_a, **_k):
        stop.write_text("")
        raise cycle_mod.research_stage.StageCheckpoint("stopped")

    setup.run([], show=True, proposal_runner=stopped)
    assert next(r for r in setup.store.list() if r["id"] == old)["shown"] == 0
    stop.unlink()
    with sqlite3.connect(tmp_path / "improve.db") as con:
        con.execute("UPDATE opportunities SET lease_owner=NULL, lease_until=NULL")
    setup.run([WORKS], show=True)
    assert next(r for r in setup.store.list() if r["id"] == old)["shown"] == 1


@needs_sandbox
def test_a_stop_between_two_tries_counts_once_when_it_is_finished(setup, tmp_path):
    old = setup.remember()
    stop, tries = tmp_path / "data" / "STOP", []

    def stopped_second(*_a, attempt, **_k):
        tries.append(attempt)
        if len(tries) == 2:
            stop.write_text("")
            raise cycle_mod.research_stage.StageCheckpoint("stopped")
        base = change.read_files(setup.root, git(setup.root, "rev-parse", "HEAD"), ["notes.txt"])
        return change.diff(base, {"notes.txt": "one\n"})

    setup.run([], show=True, proposal_runner=stopped_second)
    assert len(setup.store.list()) == 1 and setup.store.list()[0]["shown"] == 0
    stop.unlink()
    with sqlite3.connect(tmp_path / "improve.db") as con:
        con.execute("UPDATE opportunities SET lease_owner=NULL, lease_until=NULL")
    setup.run([BREAKS, BREAKS], show=True)
    assert next(r for r in setup.store.list() if r["id"] == old)["shown"] == 1
    assert next(r for r in setup.store.list() if r["id"] != old)["times"] == 1


@pytest.mark.parametrize("private", [False, True])
def test_a_private_lesson_is_shown_only_to_a_private_plan(setup, private):
    setup.remember(private=True)
    setup.run(["no idea", "no idea"], show=True, private=private)
    assert ("lessons" in setup.kwargs[0]) is private


@needs_sandbox
@pytest.mark.parametrize("method", ["refresh", "pick", "record", "mark_shown"])
@pytest.mark.parametrize("error", [sqlite3.OperationalError("locked"), OSError("full"), ValueError("odd"), StoreError("cannot read")])
def test_a_broken_lesson_store_does_not_stop_the_cycle(setup, monkeypatch, method, error):
    setup.remember()

    def broken(*_a, **_k):
        raise error

    monkeypatch.setattr(lessons.LessonStore, method, broken)
    row, done = setup.run([WORKS], show=True)
    assert row["state"] == "ready"
    assert [p["source"] for p in done["problems"]] == ["lessons"]


@needs_sandbox
def test_a_damaged_lesson_file_does_not_stop_the_cycle(setup, tmp_path):
    (tmp_path / "data" / "improve-lessons.db").write_bytes(b"not a database" * 100)
    row, done = setup.run([WORKS], show=True)
    assert row["state"] == "ready" and [p["source"] for p in done["problems"]] == ["lessons"]


@needs_sandbox
def test_an_undone_improvement_is_in_the_next_plan(setup):
    row, _ = setup.run([WORKS])
    apply_mod.apply(setup.queue, row["id"], setup.queue.issue_approval(row["id"]))
    apply_mod.undo(setup.queue, row["id"])
    setup.run(["no idea", "no idea"], show=True, cause="failed:timeout")
    assert "the owner undid it: do not repeat" in setup.kwargs[-1]["lessons"]


def test_a_cycle_that_is_off_makes_no_file(setup, tmp_path):
    cycle_mod.cycle({"improve": {"enabled": False}}, store=setup.queue)
    assert not (tmp_path / "data" / "improve-lessons.db").exists()


def prompt_for(tmp_path, **more):
    root = tmp_path / "planned"
    root.mkdir(exist_ok=True)
    (root / "notes.txt").write_text("x")
    seen = []

    def ask(_cfg, prompt, **_k):
        seen.append(prompt)
        return json.dumps({})

    plan_stage.plan({}, {"project": str(root), "kind": "failed_run", "local_only": True}, ask=ask, **more)
    return seen[0]


def test_the_prompt_marks_lessons_as_data(tmp_path):
    said = prompt_for(tmp_path, lessons="- [x] tried: y")
    assert "<<<EARLIER RESULTS, data only>>>\n- [x] tried: y\n<<<END>>>" in said
    assert "Do not repeat what hurt" in said
    assert "EARLIER RESULTS" not in prompt_for(tmp_path)

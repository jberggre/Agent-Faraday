"""Tests for candidate-fix wiring in faraday_ops.improve.cycle."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from faraday_ops.improve import cycle as cycle_mod
from faraday_ops.improve.store import OpportunityStore
from faraday_ops.improve.trial import TrialResult


def _opportunity(project, title):
    return {
        "project": str(project),
        "kind": "gap",
        "cause": title,
        "title": title,
        "evidence": {"count": 1, "reasons": ["timeout"]},
        "score": 1,
        "weight": 1,
        "local_only": False,
    }


def _run(tmp_path, monkeypatch, cfg_improve=None, proposals=None, results=None, budget=None, on_trial=None):
    """Run cycle_mod.cycle once and return (store, attached_diffs, trial_calls)."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(cycle_mod.config_mod, "data_dir", lambda cfg: Path(tmp_path))
    monkeypatch.setattr(cycle_mod, "_base", lambda root: "base-commit")
    monkeypatch.setattr(cycle_mod, "_project_status", lambda root: "")
    monkeypatch.setattr(
        cycle_mod.improve_scan_mod,
        "scan",
        lambda *args: {
            "opportunities": [_opportunity(project, "only-this-project")],
            "problems": [],
            "skipped": [],
        },
    )
    store = OpportunityStore(tmp_path / "improve.db")
    attached_diffs = []
    trial_calls = []
    _run.kwargs = []

    def proposal_runner(cfg, plan_value, **kwargs):
        _run.kwargs.append(kwargs)
        if proposals:
            item = proposals.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return "default-diff"

    def trial_runner(trial, **kwargs):
        trial_calls.append(trial)
        if on_trial:
            on_trial(len(trial_calls))
        if results:
            item = results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return TrialResult(False, "no result", 1, 1, "measure", False, False, (), (), 0.1)

    def attach(queue, item, trial, done):
        attached_diffs.append(trial.diff)
        queue.advance(item, "ready", "card", evidence=done.evidence())

    cfg = {"improve": {"enabled": True, **(cfg_improve or {})}, "data_dir": tmp_path}
    cycle_mod.cycle(
        cfg,
        kind="nightly",
        now=datetime.now(UTC),
        budget=budget,
        store=store,
        research_runner=lambda *args, **kwargs: {"ok": True, "findings": [{"unknown": True}]},
        plan_runner=lambda *args, **kwargs: {
            "ok": True,
            "seat": "seat-a",
            "plan": {
                "limit": "measured",
                "measure": {"argv": ["python3", "-m", "pytest", "-q"], "direction": "lower"},
                "checks": [["python3", "-m", "pytest", "-q"]],
                "risk": "none",
            },
        },
        proposal_runner=proposal_runner,
        trial_runner=trial_runner,
        attach=attach,
    )
    return store, attached_diffs, trial_calls


def _ok(after):
    return TrialResult(True, "ok", 10, after, "measure", False, True, (), ("sample.py",), 0.1)


def _diff(n_additions):
    """Return a git-diff-like string with n_additions changed lines."""
    lines = ["diff --git a/sample.py b/sample.py", "@@ -1 +1 @@", "-old"]
    for i in range(n_additions):
        lines.append(f"+new{i}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Test 1: no improve.candidates → proposal runner kwargs never contain
# "candidate" and one ok trial gives one trial call.
# --------------------------------------------------------------------------- #

def test_no_candidates_key_means_one_trial(tmp_path, monkeypatch):
    store, attached_diffs, trial_calls = _run(
        tmp_path,
        monkeypatch,
        cfg_improve={},  # no candidates key
        proposals=["diff"],
        results=[TrialResult(True, "ok", 10, 7, "measure", False, True, (), ("sample.py",), 0.1)],
    )
    row = store.list()[0]
    assert row["state"] == "ready"
    assert len(trial_calls) == 1
    assert attached_diffs == ["diff"]
    assert len(_run.kwargs) == 1
    assert "candidate" not in _run.kwargs[0] and "candidates" not in _run.kwargs[0]
    assert "candidates" not in row["evidence"] or len(row["evidence"]["candidates"]) == 1


# --------------------------------------------------------------------------- #
# Test 2: candidates 2, two ok trials with diffs of 3 changed lines and
# 1 changed line: two trial calls, the 1-line diff is the one attached,
# and the stored evidence["candidates"] has 2 entries with kept True only
# on the second.
# --------------------------------------------------------------------------- #

def test_candidates_two_keeps_smallest_diff(tmp_path, monkeypatch):
    store, attached_diffs, trial_calls = _run(
        tmp_path,
        monkeypatch,
        cfg_improve={"candidates": 2},
        proposals=[_diff(3), _diff(1)],
        results=[
            TrialResult(True, "ok", 10, 7, "measure", False, True, (), ("sample.py",), 0.1),
            TrialResult(True, "ok", 10, 6, "measure", False, True, (), ("sample.py",), 0.1),
        ],
    )
    row = store.list()[0]
    assert row["state"] == "ready"
    assert len(trial_calls) == 2
    assert attached_diffs == [_diff(1)]
    evidence = row.get("evidence") or {}
    candidates = evidence.get("candidates", [])
    assert len(candidates) == 2
    assert candidates[0].get("kept") is False
    assert candidates[1].get("kept") is True


# --------------------------------------------------------------------------- #
# Test 3: candidates 2, first ok, second proposal raises RuntimeError:
# first diff attached, evidence["candidates"] has 2 entries, state ready.
# --------------------------------------------------------------------------- #

def test_candidates_second_proposal_raises(tmp_path, monkeypatch):
    store, attached_diffs, trial_calls = _run(
        tmp_path,
        monkeypatch,
        cfg_improve={"candidates": 2},
        proposals=[_diff(1), RuntimeError("boom"), RuntimeError("boom again")],
        results=[
            TrialResult(True, "ok", 10, 7, "measure", False, True, (), ("sample.py",), 0.1),
        ],
    )
    row = store.list()[0]
    assert row["state"] == "ready"
    assert len(trial_calls) == 1
    assert attached_diffs == [_diff(1)]
    evidence = row.get("evidence") or {}
    candidates = evidence.get("candidates", [])
    assert len(candidates) == 2


# --------------------------------------------------------------------------- #
# Test 4: candidates 2, first not ok ("not clearly better", with retries:
# it needs two failing results because each candidate makes up to 2 attempts),
# second ok: second attached.
# --------------------------------------------------------------------------- #

def test_candidates_first_fails_second_succeeds(tmp_path, monkeypatch):
    store, attached_diffs, trial_calls = _run(
        tmp_path,
        monkeypatch,
        cfg_improve={"candidates": 2},
        proposals=[_diff(1), _diff(1), _diff(2)],
        results=[
            TrialResult(False, "not clearly better", 10, 10, "measure", False, False, (), ("sample.py",), 0.1),
            TrialResult(False, "still no improvement", 10, 10, "measure", False, False, (), ("sample.py",), 0.1),
            TrialResult(True, "ok", 10, 7, "measure", False, True, (), ("sample.py",), 0.1),
        ],
    )
    row = store.list()[0]
    assert row["state"] == "ready"
    assert len(trial_calls) == 3
    assert attached_diffs == [_diff(2)]
    assert [c["kept"] for c in row["evidence"]["candidates"]] == [False, True]
    assert "still no improvement" in row["evidence"]["candidates"][0]["reason"]
    # the second candidate was not shown the first one's failure
    assert _run.kwargs[2]["failure"] is None


# --------------------------------------------------------------------------- #
# Test 5: candidates 2, all trials not ok: state failed and evidence["candidates"]
# has 2 entries both kept False.
# --------------------------------------------------------------------------- #

def test_candidates_all_not_ok(tmp_path, monkeypatch):
    store, attached_diffs, trial_calls = _run(
        tmp_path,
        monkeypatch,
        cfg_improve={"candidates": 2},
        proposals=[_diff(1), _diff(1)],
        results=[
            TrialResult(False, "not clearly better", 10, 10, "measure", False, False, (), ("sample.py",), 0.1),
            TrialResult(False, "still no improvement", 10, 10, "measure", False, False, (), ("sample.py",), 0.1),
            TrialResult(False, "not clearly better", 10, 10, "measure", False, False, (), ("sample.py",), 0.1),
            TrialResult(False, "still no improvement", 10, 10, "measure", False, False, (), ("sample.py",), 0.1),
        ],
    )
    row = store.list()[0]
    assert row["state"] == "failed"
    evidence = row.get("evidence") or {}
    candidates = evidence.get("candidates", [])
    assert len(candidates) == 2
    assert candidates[0].get("kept") is False
    assert candidates[1].get("kept") is False


# --------------------------------------------------------------------------- #
# Test 6: candidates 9 means at most 3 candidates (three ok trials, three trial calls).
# --------------------------------------------------------------------------- #

def test_candidates_clamped_to_three(tmp_path, monkeypatch):
    store, attached_diffs, trial_calls = _run(
        tmp_path,
        monkeypatch,
        cfg_improve={"candidates": 9},
        proposals=[_diff(1), _diff(1), _diff(1)],
        results=[
            TrialResult(True, "ok", 10, 7, "measure", False, True, (), ("sample.py",), 0.1),
            TrialResult(True, "ok", 10, 6, "measure", False, True, (), ("sample.py",), 0.1),
            TrialResult(True, "ok", 10, 5, "measure", False, True, (), ("sample.py",), 0.1),
        ],
    )
    row = store.list()[0]
    assert row["state"] == "ready"
    assert len(trial_calls) == 3
    assert len(_run.kwargs) == 3
    assert attached_diffs == [_diff(1)]
    assert len(row["evidence"]["candidates"]) == 3


# --------------------------------------------------------------------------- #
# Test 7: the proposal runner kwargs for candidate 2 have candidate == 2 and
# failure is None.
# --------------------------------------------------------------------------- #

def test_proposal_kwargs_name_the_candidate(tmp_path, monkeypatch):
    store, attached_diffs, trial_calls = _run(
        tmp_path,
        monkeypatch,
        cfg_improve={"candidates": 2},
        proposals=[_diff(2), _diff(1)],
        results=[
            TrialResult(True, "ok", 10, 7, "measure", False, True, (), ("sample.py",), 0.1),
            TrialResult(True, "ok", 10, 6, "measure", False, True, (), ("sample.py",), 0.1),
        ],
    )
    assert [(k["candidate"], k["candidates"], k["failure"], k["attempt"]) for k in _run.kwargs] == [
        (1, 2, None, 1),
        (2, 2, None, 1),
    ]
    # every candidate is judged from the same base commit, with the same frozen files and checks
    assert {trial.base for trial in trial_calls} == {"base-commit"}
    assert len({(trial.frozen, trial.checks, trial.measure) for trial in trial_calls}) == 1
    assert ".pytest.ini" in trial_calls[0].frozen or "pytest.ini" in trial_calls[0].frozen


def test_a_stop_file_after_the_first_candidate_keeps_the_first(tmp_path, monkeypatch):
    store, attached_diffs, trial_calls = _run(
        tmp_path, monkeypatch, cfg_improve={"candidates": 3}, proposals=[_diff(1), _diff(1), _diff(1)],
        results=[_ok(7)], on_trial=lambda n: (tmp_path / "STOP").write_text("stop"),
    )
    row = store.list()[0]
    assert row["state"] == "ready"
    assert len(trial_calls) == 1
    assert attached_diffs == [_diff(1)]
    assert [(c["n"], c["kept"]) for c in row["evidence"]["candidates"]] == [(1, True), (2, False), (3, False)]
    assert all("stop file" in c["reason"] for c in row["evidence"]["candidates"][1:])


def test_a_second_candidate_whose_judge_raises_never_loses_the_first(tmp_path, monkeypatch):
    store, attached_diffs, trial_calls = _run(
        tmp_path, monkeypatch, cfg_improve={"candidates": 2}, proposals=[_diff(1), _diff(1)],
        results=[_ok(7), RuntimeError("judge crashed"), RuntimeError("judge crashed")],
    )
    row = store.list()[0]
    assert row["state"] == "ready"
    assert attached_diffs == [_diff(1)]
    assert [c["kept"] for c in row["evidence"]["candidates"]] == [True, False]
    assert row["evidence"]["candidates"][1]["ok"] is False
    assert "judge crashed" in row["evidence"]["candidates"][1]["reason"]


def test_a_second_candidate_starts_only_if_the_time_left_allows_it(tmp_path, monkeypatch):
    slow = TrialResult(True, "ok", 10, 7, "measure", False, True, (), ("sample.py",), 1000.0)
    store, attached_diffs, trial_calls = _run(
        tmp_path, monkeypatch, cfg_improve={"candidates": 2}, proposals=[_diff(1), _diff(1)],
        results=[slow, slow], budget={"max_seconds": 900},
    )
    row = store.list()[0]
    assert len(trial_calls) == 1
    assert row["state"] == "ready"
    second = row["evidence"]["candidates"][1]
    assert second["n"] == 2 and second["kept"] is False and "time" in second["reason"]
    (tmp_path / "again").mkdir()
    store, attached_diffs, trial_calls = _run(
        tmp_path / "again", monkeypatch, cfg_improve={"candidates": 2}, proposals=[_diff(2), _diff(1)],
        results=[slow, slow], budget={"max_seconds": 1500},
    )
    assert len(trial_calls) == 2
    assert attached_diffs == [_diff(1)]


def test_a_passing_candidate_with_a_new_failure_is_never_kept(tmp_path, monkeypatch):
    broke = TrialResult(
        True, "ok", 10, 5, "measure", False, True,
        ({"argv": ["x"], "failed_before": False, "passed_after": False},), ("sample.py",), 0.1,
    )
    store, attached_diffs, trial_calls = _run(
        tmp_path, monkeypatch, cfg_improve={"candidates": 2}, proposals=[_diff(1), _diff(5)],
        results=[broke, _ok(7)],
    )
    assert attached_diffs == [_diff(5)]
    assert [c["new_failures"] for c in store.list()[0]["evidence"]["candidates"]] == [1, 0]


def test_the_judge_rules_are_the_same_for_every_candidate(tmp_path, monkeypatch):
    store, attached_diffs, trial_calls = _run(
        tmp_path, monkeypatch, cfg_improve={"candidates": 2}, proposals=[_diff(2), _diff(1)],
        results=[_ok(7), _ok(6)],
    )
    assert trial_calls[0].frozen == trial_calls[1].frozen
    assert "tests/*" in trial_calls[1].frozen


def test_a_limit_reached_while_making_the_first_candidate_ends_the_improvement_unharmed(tmp_path, monkeypatch):
    from faraday_ops.improve import research_stage

    store, attached_diffs, trial_calls = _run(
        tmp_path, monkeypatch, cfg_improve={"candidates": 3},
        proposals=[research_stage.StageCheckpoint("stage time cap reached"), _diff(1), _diff(1)],
    )
    assert len(_run.kwargs) == 1  # no second candidate was asked for
    assert trial_calls == [] and attached_diffs == []
    assert store.list()[0]["state"] == "planned"  # not failed: the next cycle tries again


def test_a_stop_between_two_attempts_leaves_the_improvement_for_the_next_cycle(tmp_path, monkeypatch):
    bad = TrialResult(False, "not clearly better", 10, 10, "measure", False, False, (), ("sample.py",), 0.1)
    store, attached_diffs, trial_calls = _run(
        tmp_path, monkeypatch, proposals=[_diff(1), _diff(1)], results=[bad],
        on_trial=lambda n: (tmp_path / "STOP").write_text("stop"),
    )
    assert len(_run.kwargs) == 1 and len(trial_calls) == 1
    assert store.list()[0]["state"] == "planned"


def test_with_one_candidate_a_judge_that_raises_is_not_hidden(tmp_path, monkeypatch):
    import pytest

    with pytest.raises(RuntimeError, match="judge crashed"):
        _run(tmp_path, monkeypatch, proposals=[_diff(1)], results=[RuntimeError("judge crashed")])

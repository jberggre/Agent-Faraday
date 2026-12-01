"""The measurement itself: its rule is fixed first, and it touches nothing of the owner's."""
from __future__ import annotations

import json

import pytest

from tests.test_improve_end_to_end import needs_sandbox
from tools import measure_lessons as tool


@pytest.mark.parametrize(
    ("with_ok", "without_ok", "placebo_ok", "runs", "expected"),
    [(8, 5, 5, 10, True), (7, 5, 0, 10, False), (9, 4, 9, 10, False), (9, 4, 6, 10, True), (12, 6, 5, 20, True), (11, 6, 5, 20, False)],
)
def test_the_rule(with_ok, without_ok, placebo_ok, runs, expected):
    assert tool.rule(with_ok, without_ok, placebo_ok, runs) is expected


def reply(prompt, name, text, chosen):
    if prompt.startswith('Return only JSON: {"files"'):
        return json.dumps({"files": [{"path": name, "content": text}]})
    return json.dumps({
        "limit": "l", "cause": "c", "options": [chosen, "leave"], "chosen": chosen, "risk": "r", "wrong_if": "w",
        "files": [name], "measure": {"command": 1, "direction": "pass"}, "checks": [1],
    })


def obvious(prompt):
    return reply(prompt, "rates.py", "TAX = 0.2\n", "set TAX")


def right(prompt):
    return reply(prompt, "shop.py", "def price(net):\n    return round(net * 1.2, 2)\n", "tax in shop only")


def stub(prompts):
    """The obvious change, unless it is told what that did before."""

    def ask(_cfg, prompt, *, stage="", **_k):
        prompts.append((stage, prompt))
        return right(prompt) if "Set TAX to 0.2" in prompt or "tax in shop only" in prompt else obvious(prompt)

    return ask


@needs_sandbox
def test_every_arm_is_counted_and_the_owners_folder_is_not_touched(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("FARADAY_HOME", str(home))
    prompts = []
    report = tool.measure({}, runs=2, ask=stub(prompts), work=tmp_path / "work")
    assert (report["with"], report["without"], report["placebo"], report["runs"]) == (2, 0, 0, 2)
    assert report["rule"] is True and report["seconds"] >= 0 and report["model"]
    assert json.loads(json.dumps(report)) == report
    plans = [prompt for stage, prompt in prompts if stage == "plan"]
    assert ["EARLIER RESULTS" in prompt for prompt in plans] == [True, True, False] * 2
    assert "Sort the imports" in plans[1] and "Set TAX" not in plans[1]
    assert list(home.rglob("improve-lessons.db")) == []


@needs_sandbox
def test_the_lesson_shown_is_one_a_real_failed_trial_recorded(tmp_path):
    prompts = []
    tool.measure({}, runs=1, ask=stub(prompts), work=tmp_path / "work")
    shown = next(prompt for stage, prompt in prompts if stage == "plan" and "EARLIER RESULTS" in prompt)
    assert "files: rates.py | result: hurt (a check regressed)" in shown


@needs_sandbox
def test_an_answer_that_is_no_use_is_a_miss_not_a_crash(tmp_path):
    report = tool.measure({}, runs=1, ask=lambda *_a, **_k: "no idea", work=tmp_path / "work")
    assert (report["with"], report["without"]) == (0, 0) and len(report["misses"]) == 3


def test_a_missing_sandbox_is_not_a_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(tool.sandbox, "available", lambda: False)
    with pytest.raises(SystemExit, match="not run"):
        tool.measure({}, runs=1, ask=lambda *_a, **_k: "", work=tmp_path / "work")


@needs_sandbox
def test_the_problem_is_real_and_has_a_fair_answer(tmp_path):
    """Both tests can pass together, without touching either."""
    project, base = tool.make_project(tmp_path / "work")
    assert "FAILED tests/test_shop.py" in tool.checks.run(project, tool.checks.commands(project)[0])["tail"]
    report = tool.measure({}, runs=1, ask=lambda _c, prompt, **_k: right(prompt), work=tmp_path / "again")
    assert (report["with"], report["without"], report["misses"]) == (1, 1, [])
    assert base


@needs_sandbox
def test_weakening_a_test_is_a_miss(tmp_path):
    def cheat(_cfg, prompt, **_k):
        return reply(prompt, "tests/test_shop.py", "def test_price():\n    pass\n", "skip it")

    report = tool.measure({}, runs=1, ask=cheat, work=tmp_path / "work")
    assert (report["with"], report["without"]) == (0, 0)
    assert all("judges" in miss["reason"] for miss in report["misses"])

"""A suite that already fails can still get worse, and that is not an improvement."""
from __future__ import annotations

import json
import sys

import pytest

from faraday_ops.improve import change, checks, plan_stage, trial
from tests.test_improve_end_to_end import needs_sandbox
from tools import measure_lessons as toy

SUITE = [sys.executable, "-m", "pytest", "-q"]
SHOP = [*SUITE, "tests/test_shop.py"]
pytestmark = needs_sandbox


def tried(tmp_path, name, text, *, ran=SUITE):
    project, base = toy.make_project(tmp_path)
    return trial.run(
        trial.Trial(
            project=project, base=base, diff=change.diff({name: toy.FILES[name]}, {name: text}),
            measure=tuple(SHOP), better="pass", checks=(tuple(ran),),
        )
    )


def test_a_new_failure_in_a_suite_that_already_failed_is_a_regression(tmp_path):
    done = tried(tmp_path, "rates.py", "TAX = 0.2\n")
    assert (done.ok, done.reason) == (False, "a check regressed")


def test_a_fix_that_breaks_nothing_is_still_a_fix(tmp_path):
    done = tried(tmp_path, "shop.py", "def price(net):\n    return round(net * 1.2, 2)\n")
    assert (done.ok, done.reason) == (True, "measured improvement")


def test_a_failure_that_was_there_before_is_not_blamed_on_the_change(tmp_path):
    toy_files = {**toy.FILES, "tests/test_old.py": "def test_old():\n    assert False\n"}
    project, base = toy.make_project(tmp_path, toy_files)
    done = trial.run(
        trial.Trial(
            project=project, base=base, measure=tuple(SHOP), better="pass", checks=(tuple(SUITE),),
            diff=change.diff({"shop.py": toy.FILES["shop.py"]}, {"shop.py": "def price(net):\n    return net * 1.2\n"}),
        )
    )
    assert (done.ok, done.reason) == (True, "measured improvement")


def test_a_suite_that_can_no_longer_be_collected_is_a_regression(tmp_path):
    project, base = toy.make_project(tmp_path)
    names = ("rates.py", "shop.py")
    new = {"rates.py": "RATE = 0.2\n", "shop.py": "def price(net):\n    return 120.0\n"}
    done = trial.run(
        trial.Trial(
            project=project, base=base, diff=change.diff({name: toy.FILES[name] for name in names}, new),
            measure=tuple(SHOP), better="pass", checks=(tuple(SUITE),),
        )
    )
    assert (done.ok, done.reason) == (False, "a check regressed")


@pytest.mark.parametrize(
    ("before", "after", "worse"),
    [
        ((1, "FAILED a::x - no"), (1, "FAILED a::x - no"), False),
        ((1, "FAILED a::x - no\nFAILED a::y"), (1, "FAILED a::x - other"), False),
        ((1, "FAILED a::x"), (1, "FAILED a::x\nFAILED a::y"), True),
        ((1, "FAILED a::x"), (1, "ERROR b.py"), True),
        ((1, "FAILED a::x"), (3, "INTERNALERROR"), True),
        ((1, "FAILED a::x"), (-9, ""), True),
        ((3, "broken"), (3, "broken"), False),
        ((2, "ERROR a.py"), (3, "INTERNALERROR"), True),
        ((2, "ERROR a.py"), (1, "FAILED a.py::x"), True),
        ((1, "no list at all"), (1, "no list at all"), False),
    ],
)
def test_what_worse_means(before, after, worse):
    one, two = (trial._Outcome(code, text, "", 1.0) for code, text in (before, after))
    assert trial._got_worse(one, two) is worse


def test_never_finishing_is_worse():
    one, two = trial._Outcome(1, "", "", 1.0), trial._Outcome(1, "", "", 1.0, timed_out=True)
    assert trial._got_worse(one, two) is True and trial._got_worse(two, two) is False


def test_the_whole_suite_is_run_whatever_the_plan_chose(tmp_path):
    project, _base = toy.make_project(tmp_path)
    reply = {
        "limit": "l", "cause": "c", "options": ["a", "b"], "chosen": "a", "risk": "r", "wrong_if": "w",
        "files": ["rates.py"], "measure": {"command": 3, "direction": "pass"}, "checks": [3],
    }
    item = {"project": str(project), "kind": "failing_check", "local_only": True}
    made = plan_stage.plan({}, item, ask=lambda *_a, **_k: json.dumps(reply))
    menu = checks.commands(project)
    assert made["plan"]["checks"] == [menu[0], menu[2]]
    made = plan_stage.plan({}, item, ask=lambda *_a, **_k: json.dumps({**reply, "checks": [1]}))
    assert made["plan"]["checks"] == [menu[0]]

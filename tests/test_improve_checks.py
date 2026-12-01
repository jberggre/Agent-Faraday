"""What is really wrong: a project's own checks, run on what is committed, in the sandbox."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from faraday_ops.improve import change, checks, plan_stage
from faraday_ops.workbench import sandbox

needs_sandbox = pytest.mark.skipif(not sandbox.available(), reason="bubblewrap is not usable here")


def make(tmp_path: Path, test: str) -> Path:
    root = tmp_path / "toy"
    (root / "tests").mkdir(parents=True)
    (root / "calc.py").write_text("def mean(v):\n    return sum(v) / len(v)\n")
    (root / "tests" / "test_calc.py").write_text(f"from calc import mean\n\n\ndef test_it():\n    {test}\n")
    (root / "pyproject.toml").write_text('[tool.pytest.ini_options]\npythonpath = ["."]\n')
    for args in (["init", "-q", "-b", "work"], ["config", "user.name", "T"], ["config", "user.email", "t@example.com"],
                 ["add", "-A"], ["commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    return root


def row(root: Path, private=False):
    return {"path": str(root), "private": private, "weight": 2}


@needs_sandbox
def test_a_failing_check_is_found_and_named(tmp_path):
    root = make(tmp_path, "assert mean([]) == 0")
    found, problem = checks.opportunity(row(root, private=True))
    assert problem == "" and found["kind"] == "failing_check" and found["local_only"] is True
    assert found["evidence"]["ids"] == ["tests/test_calc.py::test_it"]
    assert "ZeroDivisionError" not in json.dumps(found), "output is not kept in the queue"
    assert "ZeroDivisionError" in checks.run(root, checks.commands(root)[0])["tail"]
    status = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True, check=True)
    assert status.stdout == ""


@needs_sandbox
def test_passing_checks_and_uncommitted_breakage_are_not_problems(tmp_path):
    root = make(tmp_path, "assert mean([2, 4]) == 3")
    (root / "calc.py").write_text("def mean(v):\n    raise SystemExit\n")
    assert checks.opportunity(row(root)) == (None, "")


def test_no_sandbox_is_said_and_nothing_runs(tmp_path, monkeypatch):
    root = make(tmp_path, "assert False")
    monkeypatch.setattr(checks.sandbox, "available", lambda: False)
    found, problem = checks.opportunity(row(root))
    assert found is None and "unavailable" in problem


def test_a_project_without_checks_is_quiet(tmp_path):
    assert checks.opportunity(row(tmp_path)) == (None, "")


def plan(**changes):
    return {
        "limit": "l", "cause": "c", "options": ["a", "b"], "chosen": "a", "risk": "r", "wrong_if": "w",
        "files": ["calc.py"], "measure": {"command": 1, "direction": "pass"}, "checks": [1], **changes,
    }


@pytest.mark.parametrize("wrap", ["{}", "```json\n{}\n```", "Here it is:\n{}", "```\n{}\n```\nDone."])
def test_the_plan_is_found_however_a_model_wraps_it(tmp_path, wrap):
    root = make(tmp_path, "assert True")
    value = plan_stage._with_commands(plan_stage.parse_json(wrap.replace("{}", json.dumps(plan()))), checks.commands(root))
    clean, why = plan_stage.validate_plan(root, value)
    assert clean is not None, why
    assert clean["measure"]["argv"][1:] == ["-m", "pytest", "-q"]


@pytest.mark.parametrize("number", [0, 99, -1, True])
def test_a_number_outside_the_menu_is_refused(tmp_path, number):
    root = make(tmp_path, "assert True")
    value = plan_stage._with_commands(plan(checks=[number]), checks.commands(root))
    assert plan_stage.validate_plan(root, value)[0] is None


@pytest.mark.parametrize("argv", [["rm", "-rf", "."], ["bash", "-c", "x"], ["python3", "-c", "import os"], ["curl", "x"]])
def test_a_command_of_the_models_own_is_refused(tmp_path, argv):
    root = make(tmp_path, "assert True")
    assert plan_stage.validate_plan(root, plan(measure={"argv": argv, "direction": "pass"}, checks=[argv]))[0] is None


def test_code_containing_a_fence_survives(tmp_path):
    body = "x = '''\n```\ncode\n```\n'''\n"
    reply = json.dumps({"files": [{"path": "calc.py", "content": body}]})
    for wrapped in (reply, f"```json\n{reply}\n```"):
        assert change.parse(wrapped, {"calc.py": "old\n"}) == {"calc.py": body}

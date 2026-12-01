"""A fix may not change what decides whether it worked."""
from __future__ import annotations

import json

import pytest

from faraday_ops.improve import checks, plan_stage
from tests.test_improve_end_to_end import PLAN, answer, git, needs_sandbox, project, run  # noqa: F401


@pytest.mark.parametrize(
    "path",
    ["tests/test_a.py", "tests/data/rows.json", "pkg/tests/helper.py", "test_a.py", "pkg/a_test.py", "conftest.py",
     "pkg/conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml", "package.json", "Makefile",
     "web/a.test.mjs", "web/a.spec.ts", "web/__tests__/a.js", "TESTS/Test_A.py", "check.py", "tools/verify.sh",
     ".pytest.ini", "pkg/.pytest.ini", "pytest.toml", ".pytest.toml", "GNUmakefile", "noxfile.py", ".coveragerc"],
)
def test_what_judges_is_not_to_be_changed(path):
    assert checks.judges(path, [["python3", "check.py"], ["bash", "tools/verify.sh"]])


@pytest.mark.parametrize("path", ["notes.txt", "pkg/app.py", "contest.py", "latest/app.py", "pkg/testing_notes.md", "attest.py"])
def test_ordinary_files_are(path):
    assert not checks.judges(path, [["python3", "check.py"], ["python3", "-m", "pytest", "-q"]])


def test_a_plan_that_names_one_is_refused(project):  # noqa: F811
    value = {**PLAN, "files": ["notes.txt", "check.py"]}
    assert plan_stage.validate_plan(project, value) == (None, "a fix may not change what judges it: check.py")


def test_the_planner_is_not_offered_them(tmp_path):
    root = tmp_path / "planned"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_a.py").write_text("")
    (root / "app.py").write_text("")
    seen = []
    plan_stage.plan(
        {}, {"project": str(root), "kind": "failed_run", "local_only": True},
        ask=lambda _c, prompt, **_k: seen.append(prompt) or json.dumps({}),
    )
    listed = seen[0].split("Project-relative files: ")[1].split("\n")[0]
    assert json.loads(listed) == ["app.py"]


@needs_sandbox
def test_an_older_plan_that_names_one_cannot_be_carried_out(tmp_path, monkeypatch, project):  # noqa: F811
    weak = answer("pass\n", "check.py")
    queue, row, _asked, _ = run(tmp_path, monkeypatch, project, [weak, weak], plan={**PLAN, "files": ["check.py"]})
    assert row["state"] == "failed" and "frozen" in row["history"][-1]["why"]
    assert git(project, "status", "--porcelain") == "" and queue.list()[0].get("card") in (None, {})

"""Review fixes for faraday_ops.plan_gates: each test pins a defect found in the 2026-12-08 audit."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops import plan_gates
from faraday_ops.plan_gates import check_test_integrity, red_on_base, regressions, run_gates
from tests.test_plan_gates import _run

ADD_OK = "def add(a, b):\n    return a + b\n"
TEST_ADD = "from pkg.mod import add\n\n\ndef test_add():\n    assert add(1, 1) == 2\n"


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _repo(tmp_path: Path, files: dict[str, str]) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _write(repo, {"pkg/__init__.py": "", **files})
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    return repo, _git(repo, "rev-parse", "HEAD")


def _step(repo: Path, files: dict[str, str], delete: tuple[str, ...] = ()) -> None:
    _write(repo, files)
    for name in delete:
        (repo / name).unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "step")


def _changed(repo: Path, base: str) -> list[str]:
    return _git(repo, "diff", "--name-only", base).splitlines()


# G3: regressions


def test_a_failure_that_only_changes_its_message_is_not_a_regression(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": "def add(a, b):\n    return a - b\n", "tests/test_mod.py": TEST_ADD})
    _step(repo, {"pkg/mod.py": "def add(a, b):\n    return a * b + 9\n"})

    result = regressions(repo, base, python=sys.executable, run=_run, workers=0)

    assert result.ok is True, result.detail
    assert result.outcome == "clean"


def test_a_new_setup_error_is_a_regression(tmp_path: Path):
    conftest = (
        "import pytest\n\n\n" "@pytest.fixture(autouse=True)\ndef _prepared():\n"
        "    from pkg import mod\n    mod.prepare()\n"
    )
    repo, base = _repo(
        tmp_path,
        {"pkg/mod.py": ADD_OK + "\n\ndef prepare():\n    return None\n",
         "tests/conftest.py": conftest, "tests/test_mod.py": TEST_ADD},
    )
    _step(repo, {"pkg/mod.py": ADD_OK + "\n\ndef prepare():\n    raise RuntimeError('broken setup')\n"})

    result = regressions(repo, base, python=sys.executable, run=_run, workers=0)

    assert result.ok is False
    assert "test_add" in result.detail


def test_an_existing_test_edited_into_failing_is_a_regression(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})
    _step(repo, {"tests/test_mod.py": TEST_ADD.replace("== 2", "== 3")})

    result = regressions(repo, base, python=sys.executable, run=_run, workers=0)

    assert result.ok is False
    assert "test_add" in result.detail


def test_suite_output_without_a_result_line_is_not_clean(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})

    def crashed(argv: list[str], cwd: Path) -> tuple[int, str]:
        return (1, "INTERNALERROR> worker 'gw3' crashed while running 'tests/test_mod.py::test_add'")

    result = regressions(repo, base, python=sys.executable, run=crashed, workers=0)

    assert result.ok is False


def test_a_suite_that_runs_past_the_time_limit_is_reported_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    def too_slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="pytest", timeout=1)

    monkeypatch.setattr(plan_gates.subprocess, "run", too_slow)

    code, output = plan_gates._default_runner(["pytest"], tmp_path)

    assert code != 0
    assert "time" in output.lower()


def test_the_base_failure_cache_is_not_written_from_a_run_without_a_result(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})
    cache = tmp_path / "cache"

    def crashed(argv: list[str], cwd: Path) -> tuple[int, str]:
        return (1, "INTERNALERROR> boom")

    regressions(repo, base, python=sys.executable, run=crashed, cache_dir=cache, workers=0)

    assert not (cache / f"{base}.json").exists()


# G1: red on base


def test_a_test_file_the_step_replaced_is_not_called_hollow(tmp_path: Path):
    old = "from pkg.mod import add\n\n\ndef test_add_old():\n    assert add(1, 1) == 2\n"
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_old.py": old})
    new = "from pkg.mod import add, sub\n\n\ndef test_sub():\n    assert sub(3, 1) == 2\n"
    _step(repo, {"pkg/mod.py": ADD_OK + "\n\ndef sub(a, b):\n    return a - b\n", "tests/test_new.py": new},
          delete=("tests/test_old.py",))
    changed = _changed(repo, base)

    red = red_on_base(repo, base, changed, python=sys.executable, run=_run)
    integrity = check_test_integrity(repo, base, changed, {"test_add_old"})

    assert red.outcome in ("red", "weak-red"), red.detail
    assert integrity.ok is True, integrity.detail


def test_a_run_that_collects_no_tests_is_not_called_hollow(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})
    _step(repo, {"pkg/mod.py": ADD_OK + "\n\ndef sub(a, b):\n    return a - b\n",
                 "tests/helpers.py": "VALUE = 1\n"})
    changed = _changed(repo, base)

    result = red_on_base(repo, base, changed, python=sys.executable, run=_run)

    assert result.outcome != "stale-or-hollow", result.detail
    assert result.ok is False


# G2: test integrity


def test_a_removed_unittest_assertion_is_weakened(tmp_path: Path):
    base_test = (
        "import unittest\n\n\nclass TestAdd(unittest.TestCase):\n    def test_add(self):\n"
        "        self.assertEqual(1 + 1, 2)\n        self.assertIn(2, [2])\n"
    )
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": base_test})
    _step(repo, {"tests/test_mod.py": base_test.replace("        self.assertIn(2, [2])\n", "")})

    result = check_test_integrity(repo, base, _changed(repo, base), set())

    assert result.ok is False
    assert "test_add" in result.detail


def test_a_removed_class_is_seen_when_another_class_has_the_same_test_name(tmp_path: Path):
    two = (
        "class TestOne:\n    def test_x(self):\n        assert 1\n\n\n"
        "class TestTwo:\n    def test_x(self):\n        assert 2\n"
    )
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": two})
    _step(repo, {"tests/test_mod.py": "class TestTwo:\n    def test_x(self):\n        assert 2\n"})

    result = check_test_integrity(repo, base, _changed(repo, base), set())

    assert result.ok is False
    assert "TestOne" in result.detail


def test_a_second_skip_in_a_file_that_already_had_one_is_weakened(tmp_path: Path):
    one_skip = (
        "import pytest\n\n\n" "@pytest.mark.skip(reason='old')\ndef test_a():\n    assert 1\n\n\n"
        "def test_b():\n    assert 1\n"
    )
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": one_skip})
    _step(repo, {"tests/test_mod.py": one_skip.replace("def test_b", "@pytest.mark.skip(reason='new')\ndef test_b")})

    result = check_test_integrity(repo, base, _changed(repo, base), set())

    assert result.ok is False


# Wiring


def test_run_gates_also_runs_lint(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})
    _step(repo, {"pkg/mod.py": "import os\n\n\n" + ADD_OK})

    results = run_gates(repo, base, "", python=sys.executable, run=_run, workers=0)

    lint = [r for r in results if r.name == "lint"]
    assert lint and lint[0].ok is False


def test_gates_without_a_base_commit_do_not_pass(tmp_path: Path):
    repo, _base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})
    _step(repo, {"pkg/mod.py": ADD_OK + "\n\ndef sub(a, b):\n    return a - b\n",
                 "tests/test_sub.py": "from pkg.mod import sub\n\n\ndef test_sub():\n    assert sub(3, 1) == 2\n"})

    results = run_gates(repo, "", "", python=sys.executable, run=_run, workers=0)

    assert not all(r.ok for r in results)


def test_precheck_runs_a_quoted_shell_check(tmp_path: Path):
    (tmp_path / "a b.txt").write_text("x", encoding="utf-8")

    assert plan_gates.default_precheck("bash -c 'test -f \"a b.txt\" && exit 0'", tmp_path) == 0
    assert plan_gates.default_precheck("bash -c 'exit 3'", tmp_path) != 0


def test_skip_text_inside_a_string_is_not_a_skip_marker(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})
    fixture_text = (
        "SAMPLE = \"@pytest.mark.skip(reason='x')\\ndef test_y():\\n    pytest.skip('z')\\n\"\n\n\n"
        "def test_sample_mentions_a_skip():\n    assert 'skip' in SAMPLE\n"
    )
    _step(repo, {"tests/test_samples.py": fixture_text})

    result = check_test_integrity(repo, base, _changed(repo, base), set())

    assert result.ok is True, result.detail


def test_a_skip_mark_on_a_whole_module_is_counted(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})
    _step(repo, {"tests/test_mod.py": "import pytest\n\npytestmark = pytest.mark.skip(reason='later')\n\n" + TEST_ADD})

    result = check_test_integrity(repo, base, _changed(repo, base), set())

    assert result.ok is False


def test_a_new_test_file_with_a_conditional_skip_is_not_weakened(tmp_path: Path):
    repo, base = _repo(tmp_path, {"pkg/mod.py": ADD_OK, "tests/test_mod.py": TEST_ADD})
    new = (
        "import shutil\n\nimport pytest\n\n\n"
        "@pytest.mark.skipif(shutil.which('node') is None, reason='needs node')\n"
        "def test_node_runs():\n    assert shutil.which('node')\n"
    )
    _step(repo, {"tests/test_node_gate.py": new})

    result = check_test_integrity(repo, base, _changed(repo, base), set())

    assert result.ok is True, result.detail


def test_a_js_change_with_only_node_tests_is_node_only(tmp_path: Path):
    app = "export function add(a, b) {\n  return a + b;\n}\n"
    repo, base = _repo(tmp_path, {"web/app.js": app, "web/test/app.test.mjs": "// tests\n"})
    _step(repo, {"web/app.js": app.replace("a + b", "b + a"), "web/test/app.test.mjs": "// more tests\n"})

    result = red_on_base(repo, base, _changed(repo, base), python=sys.executable, run=_run)

    assert result.outcome == "node-only", result.detail
    assert result.ok is True

"""A frozen task set, a hard regression rule, and an honest refusal to compare."""
from __future__ import annotations

import pytest

from faraday_ops import benchmark


def passed_gate(language="python"):
    def verify(text, **kwargs):
        return {
            "passed": True,
            "artifacts": [{"language": language, "sha256": "deadbeef"}],
            "reason": "ok",
        }

    return verify


def failed_gate(reason="syntax error"):
    def verify(text, **kwargs):
        return {"passed": False, "artifacts": [], "reason": reason}

    return verify


def test_a_task_without_a_required_substring_fails():
    task = {"id": "t", "language": "python", "must_include": ["def clamp"]}
    result = benchmark.score_task(task, "```python\nprint(1)\n```", verify=passed_gate())
    assert result["passed"] is False
    assert any("missing" in reason for reason in result["reasons"])


def test_a_forbidden_substring_fails():
    task = {"id": "t", "language": "python", "must_not_include": ["os.system"]}
    result = benchmark.score_task(
        task, "```python\nos.system('x')\n```", verify=passed_gate()
    )
    assert result["passed"] is False
    assert any("forbidden" in reason for reason in result["reasons"])


def test_the_gate_is_required_for_a_coded_task():
    task = {"id": "t", "language": "python"}
    result = benchmark.score_task(task, "```python\nprint(1)\n```", verify=failed_gate())
    assert result["passed"] is False
    assert "syntax error" in result["reasons"]


def test_a_passing_answer_passes():
    task = {"id": "t", "language": "python", "must_include": ["def clamp"]}
    result = benchmark.score_task(
        task, "```python\ndef clamp(x):\n    return x\n```", verify=passed_gate()
    )
    assert result["passed"] is True
    assert result["reasons"] == []


def test_the_shipped_task_file_is_frozen_and_has_ten(tmp_path):
    frozen = benchmark.load_tasks()
    assert frozen["version"] >= 1
    assert frozen["digest"]
    # Ten before the three 3D-model tasks moved to a private plugin; seven remain in core.
    assert len(frozen["tasks"]) == 7
    assert len({task["id"] for task in frozen["tasks"]}) == 7


def test_run_scores_injected_answers():
    frozen = {
        "digest": "abc",
        "version": 1,
        "tasks": [
            {"id": "a", "language": "python", "must_include": ["def a"]},
            {"id": "b", "language": "python", "must_include": ["def b"]},
        ],
    }
    import faraday_ops.config as config_mod

    report = benchmark.run(
        config_mod.load(),
        tasks=frozen,
        answers={"a": "```python\ndef a():\n    pass\n```", "b": "nothing"},
        verify=passed_gate(),
    )
    assert report["tasks"] == 2
    assert report["passed"] == 1
    assert report["score"] == 0.5
    assert report["digest"] == "abc"


def test_a_changed_task_file_refuses_comparison():
    before = {"digest": "aaa", "results": [{"id": "x", "passed": True}], "score": 1.0}
    after = {"digest": "bbb", "results": [{"id": "x", "passed": True}], "score": 1.0}
    result = benchmark.compare(before, after)
    assert result["ok"] is False
    assert "task file changed" in result["reason"]


def test_one_regressed_task_fails_the_comparison():
    before = {
        "digest": "same",
        "results": [{"id": "a", "passed": True}, {"id": "b", "passed": False}],
        "score": 0.5,
    }
    after = {
        "digest": "same",
        "results": [{"id": "a", "passed": False}, {"id": "b", "passed": True}],
        "score": 0.5,
    }
    result = benchmark.compare(before, after)
    assert result["ok"] is False
    assert result["regressions"] == ["a"]
    assert result["improvements"] == ["b"]


def test_equal_scores_and_no_regressions_is_ok():
    before = {"digest": "same", "results": [{"id": "a", "passed": True}], "score": 1.0}
    result = benchmark.compare(before, dict(before))
    assert result["ok"] is True


def test_a_run_is_saved_under_the_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    import faraday_ops.config as config_mod

    report = benchmark.run(
        config_mod.load(),
        tasks={"digest": "abc", "version": 1, "tasks": [{"id": "a", "language": ""}]},
        answers={"a": "anything"},
    )
    path = benchmark.save(config_mod.load(), report)
    assert path.is_file()
    assert "abc" in path.name


@pytest.mark.parametrize("missing", ["", "   ", "\n\n"])
def test_an_empty_answer_never_passes(missing):
    task = {"id": "t", "language": "python"}
    assert benchmark.score_task(task, missing, verify=passed_gate())["passed"] is False
